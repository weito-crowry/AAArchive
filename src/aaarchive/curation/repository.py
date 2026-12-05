"""SQLite persistence and source projection for I5-A curation."""

import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, cast

from aaarchive.curation.models import (
    ArticleOrder,
    CurationEpisode,
    CurationInput,
    CurationItem,
    CurationReview,
    CurationRun,
)
from aaarchive.curation.ordering import CURATION_EPISODE_ORDER_BY, CURATION_ITEM_ORDER_BY
from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.discovery.models import SearchPage
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace, timestamp


class CurationRepository:
    """Persists curation snapshots while leaving source records untouched."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def create(self, value: CurationInput) -> CurationRun:
        with self._connection() as connection:
            with connection:
                source = _classification_run(
                    connection, self.workspace.project.id, value.classification_run_id
                )
                articles = _article_inputs(connection, source, value.article_order)
                semantic = _semantic_inputs(
                    connection,
                    self.workspace.project.id,
                    value.classification_run_id,
                    value.semantic_result_ids,
                )
                fingerprint_input = {
                    "project_id": self.workspace.project.id,
                    "classification_run_id": value.classification_run_id,
                    "classification_run_fingerprint": str(source["input_fingerprint"]),
                    "article_order": [
                        {
                            "parse_id": item.parse_id,
                            "state": item.order_state,
                            "source": item.order_source,
                            "evidence": item.evidence,
                            "aggregate_index_entry_id": item.aggregate_index_entry_id,
                            "parse_fingerprint": str(articles[item.parse_id]["input_fingerprint"]),
                        }
                        for item in value.article_order
                    ],
                    "semantic_results": [
                        {
                            "id": result_id,
                            "fingerprint": str(semantic[result_id]["result_fingerprint"]),
                        }
                        for result_id in sorted(value.semantic_result_ids)
                    ],
                    "rules_version": CURATION_RULES_VERSION,
                }
                fingerprint = _sha256_json(fingerprint_input)
                existing = connection.execute(
                    "SELECT * FROM curation_runs WHERE project_id = ? AND input_fingerprint = ?",
                    (self.workspace.project.id, fingerprint),
                ).fetchone()
                if existing is not None:
                    return _run_from_row(existing, reused=True)
                summary = _seed_summary(source, articles, semantic, value.article_order, connection)
                created_at = timestamp()
                cursor = connection.execute(
                    """INSERT INTO curation_runs (
                        project_id, classification_run_id, input_fingerprint, rules_version,
                        input_json, source_status, article_coverage, summary_json,
                        created_by, current_revision, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                    (
                        self.workspace.project.id,
                        value.classification_run_id,
                        fingerprint,
                        CURATION_RULES_VERSION,
                        _json_dumps({"article_order": value.input_json["article_order"]}),
                        str(source["status"]),
                        str(source["article_coverage"]),
                        _json_dumps(summary),
                        value.actor_label,
                        created_at,
                    ),
                )
                curation_run_id = _lastrowid(cursor)
                connection.executemany(
                    "INSERT INTO curation_run_semantic_results VALUES (?, ?)",
                    ((curation_run_id, result_id) for result_id in value.semantic_result_ids),
                )
                episode_ids = _insert_episodes(
                    connection, curation_run_id, value.article_order, articles
                )
                _insert_listed_seeds(
                    connection,
                    curation_run_id,
                    value.classification_run_id,
                    value.article_order,
                    episode_ids,
                    semantic,
                    created_at,
                )
                _insert_unassigned_seeds(
                    connection,
                    curation_run_id,
                    value.classification_run_id,
                    semantic,
                    created_at,
                )
                run_row = connection.execute(
                    "SELECT * FROM curation_runs WHERE id = ?", (curation_run_id,)
                ).fetchone()
                if run_row is None:
                    raise WorkspaceError("curation run could not be read after creation")
                return _run_from_row(run_row)

    def get_run(self, curation_run_id: int) -> CurationRun | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM curation_runs WHERE project_id = ? AND id = ?",
                (self.workspace.project.id, curation_run_id),
            ).fetchone()
        return None if row is None else _run_from_row(row)

    def list_runs(self, *, limit: int, offset: int) -> SearchPage[CurationRun]:
        with self._connection() as connection:
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM curation_runs WHERE project_id = ?",
                    (self.workspace.project.id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                "SELECT * FROM curation_runs WHERE project_id = ? "
                "ORDER BY id DESC LIMIT ? OFFSET ?",
                (self.workspace.project.id, limit, offset),
            ).fetchall()
        return SearchPage(total, limit, offset, tuple(_run_from_row(row) for row in rows))

    def list_episodes(
        self, curation_run_id: int, *, limit: int, offset: int
    ) -> SearchPage[CurationEpisode]:
        with self._connection() as connection:
            _require_curation(connection, self.workspace.project.id, curation_run_id)
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM curation_episodes WHERE curation_run_id = ? "
                    "AND merged_into_episode_id IS NULL",
                    (curation_run_id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                """SELECT e.*,
                      (SELECT COUNT(*) FROM curation_items i WHERE i.episode_id=e.id) item_count,
                      (SELECT COUNT(*) FROM curation_items i WHERE i.episode_id=e.id
                       AND i.acceptance='pending') pending_count
                   FROM curation_episodes e WHERE e.curation_run_id = ?
                     AND e.merged_into_episode_id IS NULL
                   ORDER BY """
                + CURATION_EPISODE_ORDER_BY
                + " LIMIT ? OFFSET ?",
                (curation_run_id, limit, offset),
            ).fetchall()
        return SearchPage(total, limit, offset, tuple(_episode_from_row(row) for row in rows))

    def list_items(
        self,
        curation_run_id: int,
        *,
        limit: int,
        offset: int,
        episode_id: int | None = None,
        acceptance: str | None = None,
        section: str | None = None,
        eligibility: str | None = None,
        unassigned_only: bool = False,
        actor_status: str | None = None,
        listing_status: str | None = None,
        work_belonging: str | None = None,
        post_kind: str | None = None,
    ) -> SearchPage[CurationItem]:
        where = ["i.curation_run_id = ?"]
        params: list[object] = [curation_run_id]
        if episode_id is not None:
            where.append("i.episode_id = ?")
            params.append(episode_id)
        if acceptance is not None:
            where.append("i.acceptance = ?")
            params.append(acceptance)
        if section is not None:
            where.append("i.section = ?")
            params.append(section)
        if eligibility is not None:
            where.append("i.eligibility = ?")
            params.append(eligibility)
        if unassigned_only:
            where.append("i.episode_id IS NULL")
        if actor_status is not None:
            where.append(
                "COALESCE((SELECT CASE WHEN p.post_id=o.original_post_id "
                "AND sha256_text(p.body)=o.body_sha256 THEN o.actor_status "
                "ELSE pc.actor_status END FROM curation_author_overrides o "
                "LEFT JOIN post_observations p ON p.id=o.post_observation_id "
                "WHERE o.curation_run_id=i.curation_run_id "
                "AND o.classification_post_id=COALESCE(s.classification_post_id, "
                "i.classification_post_id) ORDER BY o.revision DESC, o.id DESC LIMIT 1), "
                "pc.actor_status, 'unknown') = ?"
            )
            params.append(actor_status)
        if listing_status is not None:
            where.append("COALESCE(pc.listing_status, 'unknown') = ?")
            params.append(listing_status)
        for column, value in (("work_belonging", work_belonging), ("post_kind", post_kind)):
            if value is not None:
                where.append(
                    "EXISTS (SELECT 1 FROM curation_run_semantic_results x "
                    "JOIN semantic_results sr ON sr.id=x.semantic_result_id "
                    "JOIN semantic_tasks st ON st.id=sr.semantic_task_id "
                    "WHERE x.curation_run_id=i.curation_run_id "
                    "AND st.classification_post_id=COALESCE(s.classification_post_id, "
                    "i.classification_post_id) AND sr." + column + "=?)"
                )
                params.append(value)
        predicate = " AND ".join(where)
        with self._connection() as connection:
            _require_curation(connection, self.workspace.project.id, curation_run_id)
            total = int(
                connection.execute(
                    """SELECT COUNT(*) FROM curation_items i
                   LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
                   LEFT JOIN post_classifications pc
                     ON pc.id=COALESCE(s.classification_post_id, i.classification_post_id)
                   WHERE """
                    + predicate,
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                """SELECT i.*, s.resolution_status, s.eligibility, s.reason_code,
                          s.evidence_json seed_evidence_json,
                          COALESCE(i.classification_post_id, s.classification_post_id)
                              classification_post_id,
                          COALESCE(i.original_post_id, s.original_post_id) original_post_id,
                          COALESCE(i.post_observation_id, s.post_observation_id)
                              post_observation_id,
                          COALESCE(i.post_parse_id, s.post_parse_id) post_parse_id,
                          COALESCE(i.post_ordinal, s.post_ordinal) post_ordinal,
                          COALESCE(i.article_parse_id, s.article_parse_id) article_parse_id,
                          COALESCE(i.listed_post_id, s.listed_post_id) listed_post_id,
                          COALESCE(i.listed_ordinal, s.listed_ordinal) listed_ordinal,
                          COALESCE(i.match_run_id, s.match_run_id) match_run_id,
                          COALESCE(i.match_candidate_id, s.match_candidate_id) match_candidate_id,
                          COALESCE(i.source_body_sha256, s.body_sha256) body_sha256,
                          pc.actor_status actor_status_i4a,
                          pc.work_belonging i4a_work_belonging
                   FROM curation_items i LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
                   LEFT JOIN post_classifications pc
                     ON pc.id=COALESCE(s.classification_post_id, i.classification_post_id)
                   LEFT JOIN curation_episodes e
                     ON e.id=i.episode_id AND e.curation_run_id=i.curation_run_id
                        AND e.merged_into_episode_id IS NULL
                   WHERE """
                + predicate
                + " ORDER BY "
                + CURATION_ITEM_ORDER_BY
                + " LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = tuple(self._item_from_row(connection, row) for row in rows)
        return SearchPage(total, limit, offset, items)

    def list_reviews(
        self,
        curation_run_id: int,
        *,
        limit: int,
        offset: int,
        review_kind: str | None = None,
        status: str | None = None,
        relation_type: str | None = None,
        classification_post_id: int | None = None,
    ) -> SearchPage[CurationReview]:
        clauses = ["review_rows.curation_run_id=?"]
        params: list[object] = [curation_run_id]
        for column, value in (
            ("review_kind", review_kind),
            ("relation_type", relation_type),
            ("classification_post_id", classification_post_id),
        ):
            if value is not None:
                clauses.append(f"review_rows.{column}=?")
                params.append(value)
        if status == "stale":
            clauses.append("review_rows.stale=1")
        elif status is not None:
            clauses.append("review_rows.status=?")
            params.append(status)
        predicate = " AND ".join(clauses)
        cte = """WITH override_rows AS (
                SELECT o.*, pc.actor_status actor_status_i4a,
                       CASE WHEN po.id IS NULL OR po.post_id!=o.original_post_id
                              OR sha256_text(po.body)!=o.body_sha256
                            THEN 1 ELSE 0 END stale,
                       CASE WHEN o.id=(SELECT MAX(latest.id) FROM curation_author_overrides latest
                                       WHERE latest.curation_run_id=o.curation_run_id
                                         AND latest.classification_post_id=o.classification_post_id)
                            THEN 1 ELSE 0 END current
                FROM curation_author_overrides o
                JOIN post_classifications pc ON pc.id=o.classification_post_id
                LEFT JOIN post_observations po ON po.id=o.post_observation_id
                WHERE o.curation_run_id=?
            ), review_rows AS (
                SELECT r.curation_run_id, r.id, 'relation' review_kind, r.status,
                       1 current,
                       CASE WHEN r.relation_type='correction' AND r.status='applied'
                                  AND (ti.id IS NULL OR tp.body IS NULL
                                       OR sha256_text(tp.body)!=r.target_body_sha256
                                       OR (r.replacement_kind='source_body'
                                           AND (sp.body IS NULL
                                                OR sha256_text(sp.body)!=r.source_body_sha256)))
                            THEN 1 ELSE 0 END stale,
                       r.created_at, r.reason, r.evidence_json evidence_payload,
                       r.relation_type, r.source_item_id, r.target_item_id,
                       r.target_episode_id, r.target_start_cp, r.target_end_cp,
                       r.replacement_kind, NULL classification_post_id,
                       NULL original_post_id, NULL post_observation_id,
                       NULL actor_status_i4a, NULL actor_status_effective,
                       NULL actor_label, r.updated_revision revision
                FROM curation_relations r
                LEFT JOIN curation_items ti ON ti.id=r.target_item_id
                  AND ti.curation_run_id=r.curation_run_id
                LEFT JOIN post_observations tp ON tp.id=ti.post_observation_id
                LEFT JOIN curation_items si ON si.id=r.source_item_id
                  AND si.curation_run_id=r.curation_run_id
                LEFT JOIN post_observations sp ON sp.id=si.post_observation_id
                WHERE r.curation_run_id=?
                UNION ALL
                SELECT o.curation_run_id, o.id, 'author_override',
                       CASE WHEN o.stale=1 THEN 'stale'
                            WHEN o.current=1 THEN 'active' ELSE 'superseded' END,
                       o.current, o.stale, o.created_at, o.reason,
                       o.evidence_observation_ids_json evidence_payload,
                       NULL relation_type, NULL source_item_id, NULL target_item_id,
                       NULL target_episode_id, NULL target_start_cp, NULL target_end_cp,
                       NULL replacement_kind, o.classification_post_id, o.original_post_id,
                       o.post_observation_id, o.actor_status_i4a,
                       CASE WHEN o.stale=1 THEN o.actor_status_i4a ELSE o.actor_status END,
                       o.actor_label, o.revision
                FROM override_rows o
            ) """
        with self._connection() as connection:
            _require_curation(connection, self.workspace.project.id, curation_run_id)
            total = int(
                connection.execute(
                    cte + "SELECT COUNT(*) FROM review_rows WHERE " + predicate,
                    (curation_run_id, curation_run_id, *params),
                ).fetchone()[0]
            )
            rows = connection.execute(
                cte
                + "SELECT * FROM review_rows WHERE "
                + predicate
                + " ORDER BY created_at, review_kind, id LIMIT ? OFFSET ?",
                (curation_run_id, curation_run_id, *params, limit, offset),
            ).fetchall()
        return SearchPage(total, limit, offset, tuple(_review_from_row(row) for row in rows))

    def get_episode(self, curation_run_id: int, episode_id: int) -> CurationEpisode | None:
        with self._connection() as connection:
            _require_curation(connection, self.workspace.project.id, curation_run_id)
            row = connection.execute(
                """SELECT e.*,
                      (SELECT COUNT(*) FROM curation_items i WHERE i.episode_id=e.id) item_count,
                      (SELECT COUNT(*) FROM curation_items i WHERE i.episode_id=e.id
                       AND i.acceptance='pending') pending_count
                   FROM curation_episodes e WHERE e.curation_run_id=? AND e.id=?""",
                (curation_run_id, episode_id),
            ).fetchone()
        return None if row is None else _episode_from_row(row)

    def _item_from_row(self, connection: sqlite3.Connection, row: sqlite3.Row) -> CurationItem:
        seed_id = _optional_int(row["seed_item_id"])
        class_post_id = _optional_int(row["classification_post_id"])
        if seed_id is not None:
            semantic_rows = connection.execute(
                """SELECT sr.id, sr.work_belonging, sr.post_kind
                   FROM curation_seed_semantic_results x JOIN semantic_results sr
                     ON sr.id=x.semantic_result_id WHERE x.seed_item_id=? ORDER BY sr.id""",
                (seed_id,),
            ).fetchall()
        elif class_post_id is not None:
            semantic_rows = connection.execute(
                """SELECT sr.id, sr.work_belonging, sr.post_kind
                   FROM curation_run_semantic_results x JOIN semantic_results sr
                     ON sr.id=x.semantic_result_id JOIN semantic_tasks st
                     ON st.id=sr.semantic_task_id
                   WHERE x.curation_run_id=? AND st.classification_post_id=? ORDER BY sr.id""",
                (int(row["curation_run_id"]), class_post_id),
            ).fetchall()
        else:
            semantic_rows = []
        works = {str(item["work_belonging"]) for item in semantic_rows}
        kinds = {str(item["post_kind"]) for item in semantic_rows}
        result_ids = tuple(int(item["id"]) for item in semantic_rows)
        candidate_rows = (
            []
            if seed_id is None
            else connection.execute(
                """SELECT match_candidate_id, classification_post_id, original_post_id,
                          post_observation_id, mechanical_status, candidate_role,
                          active_decision, evidence_conflict, evidence_json
                   FROM curation_seed_candidates WHERE seed_item_id=?
                   ORDER BY CASE candidate_role WHEN 'selected' THEN 0 ELSE 1 END,
                            match_candidate_id""",
                (seed_id,),
            ).fetchall()
        )
        candidate_evidence_rows: list[dict[str, object]] = []
        for candidate in candidate_rows:
            candidate_evidence_rows.append(
                {
                    "match_candidate_id": int(candidate["match_candidate_id"]),
                    "classification_post_id": _optional_int(candidate["classification_post_id"]),
                    "original_post_id": _optional_int(candidate["original_post_id"]),
                    "post_observation_id": _optional_int(candidate["post_observation_id"]),
                    "mechanical_status": str(candidate["mechanical_status"]),
                    "candidate_role": str(candidate["candidate_role"]),
                    "active_decision": _optional_string(candidate["active_decision"]),
                    "evidence_conflict": bool(candidate["evidence_conflict"]),
                    "evidence": _json_object(str(candidate["evidence_json"]), "match evidence"),
                }
            )
        match_evidence = (
            {}
            if seed_id is None
            else _json_object(str(row["seed_evidence_json"]), "selected match evidence")
        )
        override = None
        if class_post_id is not None:
            override = connection.execute(
                """SELECT actor_status, body_sha256, post_observation_id
                   FROM curation_author_overrides WHERE curation_run_id=?
                     AND classification_post_id=? ORDER BY revision DESC, id DESC LIMIT 1""",
                (int(row["curation_run_id"]), class_post_id),
            ).fetchone()
        body_sha = _optional_string(row["body_sha256"])
        observation_id = _optional_int(row["post_observation_id"])
        stale = False
        effective_actor = _optional_string(row["actor_status_i4a"])
        if override is not None:
            current = connection.execute(
                "SELECT body FROM post_observations WHERE id=? AND post_id=?",
                (int(override["post_observation_id"]), _optional_int(row["original_post_id"])),
            ).fetchone()
            actual = None if current is None else _sha256_text(str(current["body"]))
            stale = actual != str(override["body_sha256"])
            if not stale:
                effective_actor = str(override["actor_status"])
        if body_sha is not None and observation_id is not None:
            current_body = connection.execute(
                "SELECT body FROM post_observations WHERE id=?", (observation_id,)
            ).fetchone()
            stale = (
                stale or current_body is None or _sha256_text(str(current_body["body"])) != body_sha
            )
        return CurationItem(
            int(row["id"]),
            int(row["curation_run_id"]),
            seed_id,
            _optional_int(row["episode_id"]),
            cast(Any, str(row["section"])),
            str(row["role"]),
            cast(Any, str(row["acceptance"])),
            int(row["item_order"]),
            str(row["reason"]),
            class_post_id,
            _optional_int(row["original_post_id"]),
            observation_id,
            _optional_int(row["post_parse_id"]),
            _optional_int(row["post_ordinal"]),
            _optional_int(row["article_parse_id"]),
            _optional_int(row["listed_post_id"]),
            _optional_int(row["listed_ordinal"]),
            _optional_int(row["match_run_id"]),
            _optional_int(row["match_candidate_id"]),
            _optional_string(row["resolution_status"]),
            _optional_string(row["eligibility"]),
            body_sha,
            _optional_string(row["actor_status_i4a"]),
            effective_actor,
            _optional_string(row["i4a_work_belonging"]),
            None if len(works) == 0 else next(iter(works)) if len(works) == 1 else "conflict",
            None if len(kinds) == 0 else next(iter(kinds)) if len(kinds) == 1 else "conflict",
            result_ids,
            stale,
            _optional_string(row["reason_code"]),
            match_evidence,
            tuple(candidate_evidence_rows),
        )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            connection.create_function("sha256_text", 1, _sha256_sql, deterministic=True)
            yield connection


CURATION_RULES_VERSION = "i5a-curation-1"


def _classification_run(
    connection: sqlite3.Connection, project_id: str, run_id: int
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM classification_runs WHERE project_id=? AND id=?", (project_id, run_id)
    ).fetchone()
    if row is None:
        raise InputValidationError("classification run was not found in this project")
    return cast(sqlite3.Row, row)


def _article_inputs(
    connection: sqlite3.Connection,
    source: sqlite3.Row,
    order: tuple[ArticleOrder, ...],
) -> dict[int, sqlite3.Row]:
    run_id = int(source["id"])
    rows = connection.execute(
        """SELECT p.id, p.page_kind, p.status, p.input_fingerprint, p.title,
                  p.final_url, p.requested_url
           FROM classification_run_articles a JOIN parse_records p ON p.id=a.article_parse_id
           WHERE a.classification_run_id=?""",
        (run_id,),
    ).fetchall()
    article_by_id = {int(row["id"]): row for row in rows}
    supplied = tuple(item.parse_id for item in order)
    if len(supplied) != len(article_by_id) or set(supplied) != set(article_by_id):
        raise InputValidationError(
            "article_order must contain every run article parse exactly once"
        )
    saved_order: dict[int, list[int]] = defaultdict(list)
    for item in order:
        parse = article_by_id[item.parse_id]
        if str(parse["page_kind"]) != "aggregator_article":
            raise InputValidationError("article_order includes a non-article parse")
        if item.order_source == "saved_index":
            if item.aggregate_index_entry_id is None:
                raise InputValidationError("saved_index order requires aggregate_index_entry_id")
            entry = connection.execute(
                """SELECT e.id, e.article_url, e.parse_id, e.ordinal, f.project_id
                   FROM aggregate_index_entries e JOIN parse_records p ON p.id=e.parse_id
                   JOIN fetch_records f ON f.id=p.fetch_id WHERE e.id=?""",
                (item.aggregate_index_entry_id,),
            ).fetchone()
            if entry is None or str(entry["project_id"]) != str(source["project_id"]):
                raise InputValidationError("aggregate index order evidence was not found")
            article_url = str(parse["final_url"] or parse["requested_url"] or "")
            if str(entry["article_url"]) != article_url:
                raise InputValidationError(
                    "aggregate index entry does not point to the article parse"
                )
            saved_order[int(entry["parse_id"])].append(int(entry["ordinal"]))
        if item.order_state == "unknown" and item.order_source not in {"unknown", "provisional"}:
            raise InputValidationError("unknown order state requires unknown or provisional source")
        if item.order_state == "confirmed" and item.order_source in {"unknown", "provisional"}:
            raise InputValidationError("confirmed order requires saved_index or agent evidence")
    if any(ordinals != sorted(ordinals) for ordinals in saved_order.values()):
        raise InputValidationError("saved index entries must follow their stored ordinal order")
    return article_by_id


def _semantic_inputs(
    connection: sqlite3.Connection,
    project_id: str,
    run_id: int,
    result_ids: tuple[int, ...],
) -> dict[int, sqlite3.Row]:
    result: dict[int, sqlite3.Row] = {}
    for start in range(0, len(result_ids), 500):
        batch = result_ids[start : start + 500]
        if not batch:
            continue
        placeholders = ",".join("?" for _ in batch)
        rows = connection.execute(
            """SELECT sr.*, t.classification_run_id, t.classification_post_id,
                      r.project_id
               FROM semantic_results sr JOIN semantic_tasks t ON t.id=sr.semantic_task_id
               JOIN classification_runs r ON r.id=t.classification_run_id
               WHERE r.project_id=? AND t.classification_run_id=? AND sr.id IN ("""
            + placeholders
            + ")",
            (project_id, run_id, *batch),
        ).fetchall()
        result.update({int(row["id"]): row for row in rows})
    if set(result) != set(result_ids):
        raise InputValidationError(
            "semantic result IDs must belong to the selected project and run"
        )
    return result


def _seed_summary(
    source: sqlite3.Row,
    articles: Mapping[int, sqlite3.Row],
    semantic: Mapping[int, sqlite3.Row],
    order: tuple[ArticleOrder, ...],
    connection: sqlite3.Connection,
) -> dict[str, object]:
    try:
        thread_parse_ids_raw = json.loads(str(source["original_thread_parse_ids_json"]))
    except json.JSONDecodeError as error:
        raise WorkspaceError("stored original thread parse IDs are invalid JSON") from error
    if not isinstance(thread_parse_ids_raw, list) or any(
        not isinstance(value, int) or isinstance(value, bool) for value in thread_parse_ids_raw
    ):
        raise WorkspaceError("stored original thread parse IDs are invalid")
    thread_parse_ids = tuple(int(value) for value in thread_parse_ids_raw)
    statuses: dict[str, int] = defaultdict(int)
    partial_ids: list[int] = []
    for parse_id in thread_parse_ids:
        row = connection.execute(
            "SELECT status FROM parse_records WHERE id=?", (parse_id,)
        ).fetchone()
        if row is None:
            raise InputValidationError("classification run references a missing thread parse")
        status = str(row["status"])
        statuses[status] += 1
        if status != "succeeded":
            partial_ids.append(parse_id)
    return {
        "classification_run_status": str(source["status"]),
        "article_coverage": str(source["article_coverage"]),
        "article_parse_count": len(articles),
        "selected_semantic_result_count": len(semantic),
        "listed_occurrence_count": 0,
        "unassigned_target_author_count": 0,
        "held_occurrence_count": 0,
        "semantic_conflict_count": 0,
        "order_unknown_count": sum(item.order_state == "unknown" for item in order),
        "order_provisional_count": sum(item.order_state == "provisional" for item in order),
        "source_thread_parse_count": len(thread_parse_ids),
        "source_thread_parse_status_counts": dict(sorted(statuses.items())),
        "source_non_succeeded_thread_parse_ids": partial_ids,
    }


def _insert_episodes(
    connection: sqlite3.Connection,
    curation_run_id: int,
    order: tuple[ArticleOrder, ...],
    articles: Mapping[int, sqlite3.Row],
) -> dict[int, int]:
    episode_ids: dict[int, int] = {}
    for sequence, item in enumerate(order, start=1):
        article = connection.execute(
            "SELECT title FROM article_observations WHERE parse_id=? ORDER BY id DESC LIMIT 1",
            (item.parse_id,),
        ).fetchone()
        title = None if article is None else _optional_string(article["title"])
        position = sequence if item.order_state != "unknown" else None
        cursor = connection.execute(
            """INSERT INTO curation_episodes (
                curation_run_id, episode_key, title, episode_order, order_state,
                order_evidence_json, source_article_parse_id, created_revision, updated_revision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)""",
            (
                curation_run_id,
                f"article:{item.parse_id}",
                title,
                position,
                item.order_state,
                _json_dumps(
                    {
                        "source": item.order_source,
                        "evidence": item.evidence,
                        "aggregate_index_entry_id": item.aggregate_index_entry_id,
                    }
                ),
                item.parse_id,
            ),
        )
        episode_id = _lastrowid(cursor)
        episode_ids[item.parse_id] = episode_id
        connection.execute(
            """INSERT INTO curation_episode_articles (
                curation_run_id, episode_id, article_parse_id, article_order, order_state,
                order_evidence_json, updated_revision
            ) VALUES (?, ?, ?, ?, ?, ?, 0)""",
            (
                curation_run_id,
                episode_id,
                item.parse_id,
                sequence - 1,
                item.order_state,
                _json_dumps(
                    {
                        "source": item.order_source,
                        "evidence": item.evidence,
                        "aggregate_index_entry_id": item.aggregate_index_entry_id,
                    }
                ),
            ),
        )
    return episode_ids


def _insert_listed_seeds(
    connection: sqlite3.Connection,
    curation_run_id: int,
    classification_run_id: int,
    order: tuple[ArticleOrder, ...],
    episode_ids: Mapping[int, int],
    semantic: Mapping[int, sqlite3.Row],
    created_at: str,
) -> None:
    semantic_by_post = _semantic_by_post(semantic)
    article_order = {item.parse_id: index for index, item in enumerate(order)}
    rows = connection.execute(
        """SELECT li.*, pc.actor_status, pc.selected_observation_id,
                  po.parse_id post_parse_id, po.ordinal post_ordinal, po.body,
                  po.body_state, cand.match_candidate_id selected_id,
                  cand.mechanical_status selected_status,
                  cand.candidate_role selected_role, cand.active_decision selected_decision,
                  cand.evidence_conflict selected_conflict,
                  mc.evidence_json selected_evidence,
                  (SELECT COUNT(*) FROM classification_listed_candidates candidate
                   WHERE candidate.classification_listed_item_id=li.id
                     AND candidate.mechanical_status='matched'
                     AND candidate.evidence_conflict=0
                     AND COALESCE(candidate.active_decision, 'adopt') != 'reject')
                     matched_candidate_count
           FROM classification_listed_items li
           LEFT JOIN post_classifications pc ON pc.id=li.classification_post_id
           LEFT JOIN post_observations po ON po.id=li.original_post_observation_id
           LEFT JOIN classification_listed_candidates cand
             ON cand.classification_listed_item_id=li.id
            AND cand.match_candidate_id=li.match_candidate_id
           LEFT JOIN match_candidates mc ON mc.id=cand.match_candidate_id
           WHERE li.classification_run_id=?
           ORDER BY li.article_parse_id, li.listed_ordinal, li.id""",
        (classification_run_id,),
    ).fetchall()
    counts = {"listed": 0, "held": 0, "semantic_conflict": 0}
    for row in rows:
        parse_id = int(row["article_parse_id"])
        if parse_id not in article_order:
            raise InputValidationError(
                "classification listing refers to an unselected article parse"
            )
        class_post_id = _optional_int(row["classification_post_id"])
        selected_semantics = (
            () if class_post_id is None else semantic_by_post.get(class_post_id, ())
        )
        semantic_conflict = _semantic_conflict(selected_semantics)
        linked = (
            str(row["resolution_status"]) == "linked"
            and int(row["matched_candidate_count"]) == 1
            and _optional_int(row["selected_id"]) == _optional_int(row["match_candidate_id"])
            and str(row["selected_role"] or "") == "selected"
            and str(row["selected_status"] or "") == "matched"
            and not bool(row["selected_conflict"])
            and str(row["selected_decision"] or "adopt") == "adopt"
            and _optional_int(row["original_post_id"]) is not None
            and _optional_int(row["original_post_observation_id"]) is not None
            and class_post_id is not None
            and str(row["actor_status"] or "") == "target_author"
            and str(row["body_state"] or "unknown") in {"present", "empty"}
            and not semantic_conflict
            and all(
                str(item["work_belonging"]) not in {"other_work", "unrelated"}
                and str(item["post_kind"]) != "reader"
                for item in selected_semantics
            )
        )
        eligibility = (
            "candidate"
            if linked
            else (
                "unknown"
                if str(row["resolution_status"]) == "linked"
                and str(row["actor_status"] or "unknown") == "unknown"
                else "held"
            )
        )
        if semantic_conflict:
            counts["semantic_conflict"] += 1
        if eligibility == "held":
            counts["held"] += 1
        counts["listed"] += 1
        body_hash = None if row["body"] is None else _sha256_text(str(row["body"]))
        selected_id = _optional_int(row["match_candidate_id"])
        selected_evidence = _optional_string(row["selected_evidence"])
        seed_cursor = connection.execute(
            """INSERT INTO curation_seed_items (
                curation_run_id, seed_kind, eligibility, classification_post_id,
                article_parse_id, listed_post_id, listed_ordinal, match_run_id,
                match_candidate_id, resolution_status, reason_code, evidence_json,
                original_post_id, post_observation_id, post_parse_id, post_ordinal,
                body_sha256, reason, created_at
            ) VALUES (?, 'listed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                curation_run_id,
                eligibility,
                class_post_id,
                parse_id,
                int(row["listed_post_id"]),
                int(row["listed_ordinal"]),
                int(row["match_run_id"]),
                selected_id,
                str(row["resolution_status"]),
                str(row["reason_code"]),
                selected_evidence or str(row["evidence_json"]),
                _optional_int(row["original_post_id"]),
                _optional_int(row["original_post_observation_id"]),
                _optional_int(row["post_parse_id"]),
                _optional_int(row["post_ordinal"]),
                body_hash,
                _listing_reason(row, semantic_conflict),
                created_at,
            ),
        )
        seed_id = _lastrowid(seed_cursor)
        _copy_listing_candidates(connection, int(row["id"]), seed_id)
        _link_semantic_results(connection, seed_id, selected_semantics)
        _insert_current_item(
            connection,
            curation_run_id,
            seed_id,
            episode_ids[parse_id],
            "main" if linked else "none",
            "candidate" if linked else "other",
            "pending",
            int(row["listed_ordinal"]),
            _listing_reason(row, semantic_conflict),
        )
    _update_summary_counts(connection, curation_run_id, counts)


def _insert_unassigned_seeds(
    connection: sqlite3.Connection,
    curation_run_id: int,
    classification_run_id: int,
    semantic: Mapping[int, sqlite3.Row],
    created_at: str,
) -> None:
    semantic_by_post = _semantic_by_post(semantic)
    rows = connection.execute(
        """SELECT pc.*, po.parse_id post_parse_id, po.ordinal post_ordinal,
                  po.body, po.body_state
           FROM post_classifications pc
           LEFT JOIN post_observations po ON po.id=pc.selected_observation_id
           WHERE pc.classification_run_id=? AND pc.actor_status='target_author'
             AND pc.listing_status='not_listed' ORDER BY pc.id""",
        (classification_run_id,),
    ).fetchall()
    count = 0
    held = 0
    for row in rows:
        class_post_id = int(row["id"])
        selected_semantics = semantic_by_post.get(class_post_id, ())
        conflict = _semantic_conflict(selected_semantics)
        valid_body = str(row["body_state"] or "unknown") in {"present", "empty"}
        eligibility = "candidate" if not conflict and valid_body else "held"
        if eligibility == "held":
            held += 1
        count += 1
        seed_cursor = connection.execute(
            """INSERT INTO curation_seed_items (
                curation_run_id, seed_kind, eligibility, classification_post_id,
                original_post_id, post_observation_id, post_parse_id, post_ordinal,
                evidence_json, body_sha256, reason, created_at
            ) VALUES (?, 'unassigned', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                curation_run_id,
                eligibility,
                class_post_id,
                _optional_int(row["post_id"]),
                _optional_int(row["selected_observation_id"]),
                _optional_int(row["post_parse_id"]),
                _optional_int(row["post_ordinal"]),
                str(row["evidence_json"]),
                None if row["body"] is None else _sha256_text(str(row["body"])),
                "semantic_result_conflict" if conflict else "unlisted_target_author",
                created_at,
            ),
        )
        seed_id = _lastrowid(seed_cursor)
        _link_semantic_results(connection, seed_id, selected_semantics)
        _insert_current_item(
            connection,
            curation_run_id,
            seed_id,
            None,
            "none",
            "unassigned",
            "pending",
            0,
            "not assigned to an episode",
        )
    row = connection.execute(
        "SELECT summary_json FROM curation_runs WHERE id=?", (curation_run_id,)
    ).fetchone()
    summary = _json_object(str(row[0]), "curation summary")
    summary["unassigned_target_author_count"] = count
    summary["held_unassigned_count"] = held
    connection.execute(
        "UPDATE curation_runs SET summary_json=? WHERE id=?",
        (_json_dumps(summary), curation_run_id),
    )


def _copy_listing_candidates(
    connection: sqlite3.Connection, listed_item_id: int, seed_item_id: int
) -> None:
    rows = connection.execute(
        """SELECT c.match_candidate_id, c.classification_post_id, c.original_post_id,
                  c.original_post_observation_id, c.mechanical_status, c.candidate_role,
                  c.active_decision, c.evidence_conflict, mc.evidence_json
           FROM classification_listed_candidates c
           JOIN match_candidates mc ON mc.id=c.match_candidate_id
           WHERE c.classification_listed_item_id=?
           ORDER BY c.candidate_role, c.match_candidate_id""",
        (listed_item_id,),
    ).fetchall()
    connection.executemany(
        """INSERT INTO curation_seed_candidates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            (
                seed_item_id,
                int(row["match_candidate_id"]),
                _optional_int(row["classification_post_id"]),
                _optional_int(row["original_post_id"]),
                _optional_int(row["original_post_observation_id"]),
                str(row["mechanical_status"]),
                str(row["candidate_role"]),
                _optional_string(row["active_decision"]),
                int(row["evidence_conflict"]),
                str(row["evidence_json"]),
            )
            for row in rows
        ),
    )


def _insert_current_item(
    connection: sqlite3.Connection,
    curation_run_id: int,
    seed_item_id: int,
    episode_id: int | None,
    section: str,
    role: str,
    acceptance: str,
    item_order: int,
    reason: str,
) -> None:
    seed = connection.execute(
        "SELECT * FROM curation_seed_items WHERE id=?", (seed_item_id,)
    ).fetchone()
    if seed is None:
        raise WorkspaceError("curation seed item disappeared during creation")
    connection.execute(
        """INSERT INTO curation_items (
            curation_run_id, seed_item_id, classification_post_id, original_post_id,
            post_observation_id, post_parse_id, post_ordinal, article_parse_id,
            listed_post_id, listed_ordinal, match_run_id, match_candidate_id,
            source_body_sha256, episode_id, section, role, acceptance, item_order,
            reason, eligibility, updated_revision, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
        (
            curation_run_id,
            seed_item_id,
            _optional_int(seed["classification_post_id"]),
            _optional_int(seed["original_post_id"]),
            _optional_int(seed["post_observation_id"]),
            _optional_int(seed["post_parse_id"]),
            _optional_int(seed["post_ordinal"]),
            _optional_int(seed["article_parse_id"]),
            _optional_int(seed["listed_post_id"]),
            _optional_int(seed["listed_ordinal"]),
            _optional_int(seed["match_run_id"]),
            _optional_int(seed["match_candidate_id"]),
            _optional_string(seed["body_sha256"]),
            episode_id,
            section,
            role,
            acceptance,
            item_order,
            reason,
            str(seed["eligibility"]),
            timestamp(),
        ),
    )


def _link_semantic_results(
    connection: sqlite3.Connection, seed_item_id: int, rows: Sequence[sqlite3.Row]
) -> None:
    connection.executemany(
        "INSERT INTO curation_seed_semantic_results VALUES (?, ?)",
        ((seed_item_id, int(row["id"])) for row in rows),
    )


def _semantic_by_post(
    semantic: Mapping[int, sqlite3.Row],
) -> dict[int, tuple[sqlite3.Row, ...]]:
    grouped: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in semantic.values():
        grouped[int(row["classification_post_id"])].append(row)
    return {
        post_id: tuple(sorted(rows, key=lambda item: int(item["id"])))
        for post_id, rows in grouped.items()
    }


def _semantic_conflict(rows: Sequence[sqlite3.Row]) -> bool:
    return len({(str(row["work_belonging"]), str(row["post_kind"])) for row in rows}) > 1


def _listing_reason(row: sqlite3.Row, semantic_conflict: bool) -> str:
    if semantic_conflict:
        return "conflicting_semantic_results"
    if int(row["matched_candidate_count"]) != 1:
        return "selected_match_not_unique"
    if str(row["resolution_status"]) != "linked":
        return "held_match"
    if row["selected_id"] is None:
        return "selected_match_evidence_missing"
    if str(row["actor_status"] or "unknown") != "target_author":
        return "actor_not_confirmed_target_author"
    return "provisional_article_candidate"


def _update_summary_counts(
    connection: sqlite3.Connection, curation_run_id: int, counts: Mapping[str, int]
) -> None:
    row = connection.execute(
        "SELECT summary_json FROM curation_runs WHERE id=?", (curation_run_id,)
    ).fetchone()
    summary = _json_object(str(row[0]), "curation summary")
    summary.update(
        {
            "listed_occurrence_count": counts["listed"],
            "held_occurrence_count": counts["held"],
            "semantic_conflict_count": counts["semantic_conflict"],
        }
    )
    connection.execute(
        "UPDATE curation_runs SET summary_json=? WHERE id=?",
        (_json_dumps(summary), curation_run_id),
    )


def _require_curation(
    connection: sqlite3.Connection, project_id: str, curation_run_id: int
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM curation_runs WHERE id=? AND project_id=?",
        (curation_run_id, project_id),
    ).fetchone()
    if row is None:
        raise InputValidationError("curation run was not found in this project")
    return cast(sqlite3.Row, row)


def _run_from_row(row: sqlite3.Row, *, reused: bool = False) -> CurationRun:
    return CurationRun(
        int(row["id"]),
        str(row["project_id"]),
        int(row["classification_run_id"]),
        str(row["input_fingerprint"]),
        str(row["rules_version"]),
        str(row["source_status"]),
        str(row["article_coverage"]),
        _json_object(str(row["summary_json"]), "curation summary"),
        str(row["created_by"]),
        int(row["current_revision"]),
        str(row["created_at"]),
        reused,
    )


def _review_from_row(row: sqlite3.Row) -> CurationReview:
    review_kind = str(row["review_kind"])
    try:
        evidence = json.loads(str(row["evidence_payload"]))
    except json.JSONDecodeError as error:
        raise WorkspaceError("stored curation review evidence is invalid JSON") from error
    if review_kind == "relation":
        evidence = evidence.get("observation_ids", []) if isinstance(evidence, dict) else None
    if not isinstance(evidence, list) or any(
        not isinstance(item, int) or isinstance(item, bool) for item in evidence
    ):
        raise WorkspaceError("stored curation review observation references are invalid")
    return CurationReview(
        id=int(row["id"]),
        review_kind=cast(Any, review_kind),
        status=str(row["status"]),
        current=bool(row["current"]),
        stale=bool(row["stale"]),
        created_at=str(row["created_at"]),
        reason=str(row["reason"]),
        evidence_observation_ids=tuple(int(item) for item in evidence),
        relation_type=_optional_string(row["relation_type"]),
        source_item_id=_optional_int(row["source_item_id"]),
        target_item_id=_optional_int(row["target_item_id"]),
        target_episode_id=_optional_int(row["target_episode_id"]),
        target_start_cp=_optional_int(row["target_start_cp"]),
        target_end_cp=_optional_int(row["target_end_cp"]),
        replacement_kind=_optional_string(row["replacement_kind"]),
        classification_post_id=_optional_int(row["classification_post_id"]),
        original_post_id=_optional_int(row["original_post_id"]),
        post_observation_id=_optional_int(row["post_observation_id"]),
        actor_status_i4a=_optional_string(row["actor_status_i4a"]),
        actor_status_effective=_optional_string(row["actor_status_effective"]),
        actor_label=_optional_string(row["actor_label"]),
        revision=_optional_int(row["revision"]),
    )


def _episode_from_row(row: sqlite3.Row) -> CurationEpisode:
    return CurationEpisode(
        int(row["id"]),
        int(row["curation_run_id"]),
        str(row["episode_key"]),
        _optional_string(row["title"]),
        _optional_int(row["episode_order"]),
        cast(Any, str(row["order_state"])),
        _json_object(str(row["order_evidence_json"]), "episode order evidence"),
        _optional_int(row["source_article_parse_id"]),
        _optional_int(row["merged_into_episode_id"]),
        int(row["item_count"]),
        int(row["pending_count"]),
    )


def _json_dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_object(value: str, label: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise WorkspaceError(f"stored {label} is invalid JSON") from error
    if not isinstance(parsed, dict):
        raise WorkspaceError(f"stored {label} is not a JSON object")
    return cast(dict[str, object], parsed)


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_json_dumps(value).encode("utf-8")).hexdigest()


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_sql(value: object) -> str:
    return _sha256_text(value) if isinstance(value, str) else ""


def _optional_int(value: object) -> int | None:
    return None if value is None else cast(int, value)


def _lastrowid(cursor: sqlite3.Cursor) -> int:
    if cursor.lastrowid is None:
        raise WorkspaceError("SQLite did not return the inserted row ID")
    return cursor.lastrowid


def _optional_string(value: object) -> str | None:
    return str(value) if value is not None else None
