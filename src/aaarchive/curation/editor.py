"""Atomic revisions, edit validation, and bounded effective-text projection."""

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import cast

from aaarchive.curation.limits import MAX_BODY_CHARS
from aaarchive.curation.models import CurationRevisionReceipt
from aaarchive.curation.validation import (
    enum as _enum,
)
from aaarchive.curation.validation import (
    json_dumps as _json_dumps,
)
from aaarchive.curation.validation import (
    json_ints as _json_ints,
)
from aaarchive.curation.validation import (
    json_object as _json_object,
)
from aaarchive.curation.validation import (
    optional_ids as _optional_ids,
)
from aaarchive.curation.validation import (
    optional_int as _optional_int,
)
from aaarchive.curation.validation import (
    optional_positive_id as _optional_positive_id,
)
from aaarchive.curation.validation import (
    optional_string as _optional_string,
)
from aaarchive.curation.validation import (
    optional_text as _optional_text,
)
from aaarchive.curation.validation import (
    positive_id as _positive_id,
)
from aaarchive.curation.validation import (
    positive_ids as _positive_ids,
)
from aaarchive.curation.validation import (
    positive_or_zero as _positive_or_zero,
)
from aaarchive.curation.validation import (
    require_exact_ids as _require_exact_ids,
)
from aaarchive.curation.validation import (
    require_included_post_references as _require_included_post_references,
)
from aaarchive.curation.validation import (
    required_text as _required_text,
)
from aaarchive.curation.validation import (
    revision_receipt as _revision_receipt,
)
from aaarchive.curation.validation import (
    sha256_text as _sha256_text,
)
from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace, timestamp


class CurationEditor:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def apply(
        self,
        *,
        curation_run_id: int,
        expected_revision: int,
        request_fingerprint: str,
        actor_label: str,
        operations: tuple[dict[str, object], ...],
    ) -> CurationRevisionReceipt:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            run = _curation_row(connection, self.workspace.project.id, curation_run_id)
            prior = connection.execute(
                "SELECT * FROM curation_revisions WHERE curation_run_id=? "
                "AND request_fingerprint=?",
                (curation_run_id, request_fingerprint),
            ).fetchone()
            if prior is not None:
                connection.commit()
                return _revision_receipt(prior, reused=True)
            current_revision = int(run["current_revision"])
            if expected_revision != current_revision:
                raise InputValidationError(
                    f"expected_revision {expected_revision} is stale; "
                    f"current revision is {current_revision}"
                )
            revision = current_revision + 1
            summary: dict[str, object] = {"operation_types": {}, "changed_item_count": 0}
            for index, operation in enumerate(operations):
                changed = self._apply_one(connection, run, revision, index, operation, actor_label)
                kinds = cast(dict[str, int], summary["operation_types"])
                op_type = str(operation["type"])
                kinds[op_type] = kinds.get(op_type, 0) + 1
                summary["changed_item_count"] = cast(int, summary["changed_item_count"]) + changed
            connection.execute(
                """INSERT INTO curation_revisions (
                    curation_run_id, revision, base_revision, request_fingerprint,
                    actor_label, operations_json, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    curation_run_id,
                    revision,
                    current_revision,
                    request_fingerprint,
                    actor_label,
                    _json_dumps(operations),
                    _json_dumps(summary),
                    timestamp(),
                ),
            )
            connection.execute(
                "UPDATE curation_runs SET current_revision=? WHERE id=?",
                (revision, curation_run_id),
            )
            row = connection.execute(
                "SELECT * FROM curation_revisions WHERE curation_run_id=? AND revision=?",
                (curation_run_id, revision),
            ).fetchone()
            if row is None:
                raise WorkspaceError("curation revision could not be read after saving")
            connection.commit()
            return _revision_receipt(row, reused=False)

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
        from aaarchive.curation.projection import CurationProjection

        return CurationProjection(self.workspace).projection(
            curation_run_id,
            episode_id=episode_id,
            offset=offset,
            limit=limit,
            body_item_id=body_item_id,
            body_offset=body_offset,
            body_chars=body_chars,
        )

    def progress(self, curation_run_id: int) -> dict[str, object]:
        with self._connection() as connection:
            run = _curation_row(connection, self.workspace.project.id, curation_run_id)
            counts = connection.execute(
                """SELECT COUNT(*) item_count,
                          SUM(CASE WHEN acceptance='included' THEN 1 ELSE 0 END) included_count,
                          SUM(CASE WHEN acceptance='excluded' THEN 1 ELSE 0 END) excluded_count,
                          SUM(CASE WHEN acceptance='pending' THEN 1 ELSE 0 END) pending_count,
                          SUM(CASE WHEN episode_id IS NULL THEN 1 ELSE 0 END) unassigned_count,
                          SUM(CASE WHEN i.eligibility='candidate' THEN 1 ELSE 0 END)
                              candidate_count,
                          SUM(CASE WHEN i.eligibility='held' THEN 1 ELSE 0 END) held_count,
                          SUM(CASE WHEN i.eligibility='unknown' THEN 1 ELSE 0 END) unknown_count
                   FROM curation_items i LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
                   WHERE i.curation_run_id=?""",
                (curation_run_id,),
            ).fetchone()
            diagnostics = connection.execute(
                """SELECT SUM(CASE WHEN order_state='provisional' THEN 1 ELSE 0 END) provisional,
                          SUM(CASE WHEN order_state='unknown' THEN 1 ELSE 0 END) unknown
                   FROM curation_episodes WHERE curation_run_id=?
                   AND merged_into_episode_id IS NULL""",
                (curation_run_id,),
            ).fetchone()
            stale_rows = connection.execute(
                """SELECT o.body_sha256, o.original_post_id, p.body, p.post_id
                   FROM curation_author_overrides o LEFT JOIN post_observations p
                     ON p.id=o.post_observation_id
                   WHERE o.curation_run_id=? AND o.id=(
                       SELECT latest.id FROM curation_author_overrides latest
                       WHERE latest.curation_run_id=o.curation_run_id
                         AND latest.classification_post_id=o.classification_post_id
                       ORDER BY latest.revision DESC, latest.id DESC LIMIT 1
                   )""",
                (curation_run_id,),
            ).fetchall()
            stale_count = sum(
                1
                for row in stale_rows
                if row["body"] is None
                or row["post_id"] != row["original_post_id"]
                or _sha256_text(str(row["body"])) != str(row["body_sha256"])
            )
            stale_body_rows = connection.execute(
                """SELECT i.source_body_sha256, i.original_post_id, po.body, po.post_id
                   FROM curation_items i LEFT JOIN post_observations po
                     ON po.id=i.post_observation_id
                   WHERE i.curation_run_id=? AND i.source_body_sha256 IS NOT NULL""",
                (curation_run_id,),
            ).fetchall()
            stale_body_count = sum(
                1
                for row in stale_body_rows
                if row["body"] is None
                or row["post_id"] != row["original_post_id"]
                or _sha256_text(str(row["body"])) != str(row["source_body_sha256"])
            )
            relation_counts = connection.execute(
                """SELECT status, COUNT(*) count FROM curation_relations
                   WHERE curation_run_id=? GROUP BY status""",
                (curation_run_id,),
            ).fetchall()
            summary = {
                "item_count": int(counts["item_count"] or 0),
                "included_count": int(counts["included_count"] or 0),
                "excluded_count": int(counts["excluded_count"] or 0),
                "pending_count": int(counts["pending_count"] or 0),
                "unassigned_count": int(counts["unassigned_count"] or 0),
                "candidate_count": int(counts["candidate_count"] or 0),
                "held_count": int(counts["held_count"] or 0),
                "unknown_eligibility_count": int(counts["unknown_count"] or 0),
                "episode_order_provisional_count": int(diagnostics["provisional"] or 0),
                "episode_order_unknown_count": int(diagnostics["unknown"] or 0),
                "stale_author_override_count": stale_count,
                "stale_body_reference_count": stale_body_count,
                "relation_status_counts": {
                    str(row["status"]): int(row["count"]) for row in relation_counts
                },
                "source_status": str(run["source_status"]),
                "article_coverage": str(run["article_coverage"]),
                "source_summary": _json_object(str(run["summary_json"]), "curation summary"),
                "current_revision": int(run["current_revision"]),
            }
            return summary

    def _apply_one(
        self,
        connection: sqlite3.Connection,
        run: sqlite3.Row,
        revision: int,
        operation_index: int,
        operation: dict[str, object],
        actor_label: str,
    ) -> int:
        kind = str(operation["type"])
        run_id = int(run["id"])
        if kind == "items_update":
            return self._items_update(connection, run_id, revision, operation)
        if kind == "article_candidates_update":
            return self._article_candidates_update(connection, run_id, revision, operation)
        if kind == "items_move":
            return self._items_move(connection, run_id, revision, operation)
        if kind == "items_reorder":
            return self._items_reorder(connection, run_id, revision, operation)
        if kind == "episode_create":
            self._episode_create(connection, run_id, revision, operation, operation_index)
            return 0
        if kind == "episode_update":
            self._episode_update(connection, run_id, revision, operation)
            return 0
        if kind == "episodes_reorder":
            self._episodes_reorder(connection, run_id, revision, operation)
            return 0
        if kind == "episode_split":
            return self._episode_split(connection, run_id, revision, operation, operation_index)
        if kind == "episode_merge":
            return self._episode_merge(connection, run_id, revision, operation)
        if kind == "item_add_unlisted":
            self._item_add_unlisted(connection, run, revision, operation)
            return 1
        if kind == "item_spans_set":
            self._item_spans_set(connection, run_id, revision, operation)
            return 1
        if kind == "relation_add":
            self._relation_add(connection, run_id, revision, operation)
            return 1
        if kind == "relation_status":
            self._relation_status(connection, run_id, revision, operation)
            return 1
        if kind == "author_override":
            self._author_override(connection, run, revision, operation, actor_label)
            return 1
        raise InputValidationError(f"unsupported curation operation: {kind}")

    def _items_update(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> int:
        ids = _positive_ids(operation.get("item_ids"), "item_ids")
        rows = _items_by_ids(connection, run_id, ids)
        _require_exact_ids(rows, ids, "curation item")
        fields: list[str] = []
        params: list[object] = []
        for name, allowed in (
            ("acceptance", {"included", "excluded", "pending"}),
            (
                "role",
                {
                    "candidate",
                    "main",
                    "title",
                    "bonus",
                    "reference",
                    "correction",
                    "setting",
                    "notice",
                    "chat",
                    "reader",
                    "duplicate",
                    "other",
                    "unassigned",
                },
            ),
            ("section", {"main", "supplement", "none"}),
        ):
            value = operation.get(name)
            if value is not None:
                if not isinstance(value, str) or value not in allowed:
                    raise InputValidationError(f"{name} is not supported")
                fields.append(f"{name}=?")
                params.append(value)
        reason = operation.get("reason")
        if reason is not None:
            fields.append("reason=?")
            params.append(_required_text(reason, "reason", 500))
        if not fields:
            raise InputValidationError("items_update requires a changed field")
        new_acceptance = operation.get("acceptance")
        new_role = operation.get("role")
        new_section = operation.get("section")
        proposed: list[tuple[int, int | None, int | None, str, str]] = []
        for row in rows:
            acceptance = str(new_acceptance if new_acceptance is not None else row["acceptance"])
            section = str(new_section if new_section is not None else row["section"])
            role = str(new_role if new_role is not None else row["role"])
            if acceptance == "included" and (
                section not in {"main", "supplement"} or row["episode_id"] is None
            ):
                raise InputValidationError(
                    "included items require an episode and main or supplement section"
                )
            proposed.append(
                (
                    int(row["id"]),
                    _optional_int(row["original_post_id"]),
                    _optional_int(row["episode_id"]),
                    acceptance,
                    role,
                )
            )
        _require_included_post_references(connection, run_id, proposed)
        fields.append("updated_revision=?")
        params.append(revision)
        fields.extend(["id=?", "curation_run_id=?"])
        for item_id in ids:
            connection.execute(
                "UPDATE curation_items SET "
                + ", ".join(fields[:-2])
                + " WHERE id=? AND curation_run_id=?",
                (*params, item_id, run_id),
            )
        return len(ids)

    def _article_candidates_update(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> int:
        parse_id = _positive_id(operation.get("article_parse_id"), "article_parse_id")
        acceptance = _enum(
            operation.get("acceptance"), {"included", "excluded", "pending"}, "acceptance"
        )
        role = _enum(
            operation.get("role"),
            {"main", "title", "bonus", "correction", "setting", "notice", "chat", "other"},
            "role",
        )
        section = _enum(operation.get("section"), {"main", "supplement", "none"}, "section")
        if (acceptance == "included") != (section != "none"):
            raise InputValidationError("included items require a main or supplement section")
        rows = connection.execute(
            """SELECT i.id, i.original_post_id, i.episode_id FROM curation_items i
               JOIN curation_seed_items s ON s.id=i.seed_item_id
               WHERE i.curation_run_id=? AND s.article_parse_id=?
                 AND s.seed_kind='listed' AND s.eligibility='candidate'
                 AND i.episode_id IS NOT NULL""",
            (run_id, parse_id),
        ).fetchall()
        if not rows:
            raise InputValidationError("article has no eligible provisional candidates")
        reason = _required_text(operation.get("reason"), "reason", 500)
        _require_included_post_references(
            connection,
            run_id,
            tuple(
                (
                    int(row["id"]),
                    _optional_int(row["original_post_id"]),
                    _optional_int(row["episode_id"]),
                    acceptance,
                    role,
                )
                for row in rows
            ),
        )
        connection.execute(
            """UPDATE curation_items SET acceptance=?, role=?, section=?, reason=?,
                      updated_revision=?
               WHERE curation_run_id=? AND id IN (
                   SELECT i.id FROM curation_items i
                   JOIN curation_seed_items s ON s.id=i.seed_item_id
                   WHERE i.curation_run_id=? AND s.article_parse_id=?
                     AND s.seed_kind='listed' AND s.eligibility='candidate'
                     AND i.episode_id IS NOT NULL
               )""",
            (acceptance, role, section, reason, revision, run_id, run_id, parse_id),
        )
        return len(rows)

    def _items_move(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> int:
        ids = _positive_ids(operation.get("item_ids"), "item_ids")
        rows = _items_by_ids(connection, run_id, ids)
        _require_exact_ids(rows, ids, "curation item")
        episode_id = _active_episode(connection, run_id, operation.get("episode_id"))
        section = _enum(operation.get("section"), {"main", "supplement"}, "section")
        role = _enum(
            operation.get("role"),
            {
                "candidate",
                "main",
                "title",
                "reference",
                "correction",
                "setting",
                "notice",
                "chat",
                "reader",
                "duplicate",
                "other",
            },
            "role",
        )
        acceptance = operation.get("acceptance")
        if acceptance is not None:
            acceptance = _enum(acceptance, {"included", "excluded", "pending"}, "acceptance")
        reason = _optional_text(operation.get("reason"), "reason", 500)
        reference_reason = _optional_text(
            operation.get("reference_reason"), "reference_reason", 500
        )
        by_item_post = {int(row["id"]): _optional_int(row["original_post_id"]) for row in rows}
        conflicts: list[tuple[int, int]] = []
        for item_id, post_id in by_item_post.items():
            if post_id is None:
                continue
            existing = connection.execute(
                """SELECT id FROM curation_items WHERE curation_run_id=? AND original_post_id=?
                   AND episode_id IS NOT NULL AND episode_id!=? AND id NOT IN ("""
                + ",".join("?" for _ in ids)
                + ") ORDER BY id LIMIT 1",
                (run_id, post_id, episode_id, *ids),
            ).fetchone()
            if existing is not None:
                conflicts.append((item_id, int(existing["id"])))
        if conflicts and (role != "reference" or reference_reason is None):
            raise InputValidationError(
                "cross-episode reuse of a stable post requires role=reference and reference_reason"
            )
        current = connection.execute(
            "SELECT COALESCE(MAX(item_order), -1) FROM curation_items "
            "WHERE curation_run_id=? AND episode_id=? AND section=?",
            (run_id, episode_id, section),
        ).fetchone()
        position = int(current[0]) + 1
        for item_id in ids:
            values: list[object] = [episode_id, section, role]
            updates = "episode_id=?, section=?, role=?"
            if acceptance is not None:
                updates += ", acceptance=?"
                values.append(acceptance)
            if reason is not None:
                updates += ", reason=?"
                values.append(reason)
            updates += ", item_order=?, updated_revision=?"
            values.extend([position, revision, item_id, run_id])
            connection.execute(
                f"UPDATE curation_items SET {updates} WHERE id=? AND curation_run_id=?", values
            )
            position += 1
        for source_id, target_id in conflicts:
            connection.execute(
                """INSERT INTO curation_relations (
                    curation_run_id, source_item_id, target_item_id, target_episode_id,
                    relation_type, status, reason, evidence_json, created_revision,
                    updated_revision, created_at
                ) VALUES (?, ?, ?, ?, 'intro_reference', 'applied', ?, '{}', ?, ?, ?)""",
                (
                    run_id,
                    source_id,
                    target_id,
                    episode_id,
                    reference_reason,
                    revision,
                    revision,
                    timestamp(),
                ),
            )
        return len(ids)

    def _items_reorder(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> int:
        episode_id = _active_episode(connection, run_id, operation.get("episode_id"))
        section = _enum(operation.get("section"), {"main", "supplement"}, "section")
        ids = _positive_ids(operation.get("item_ids"), "item_ids")
        rows = connection.execute(
            "SELECT id FROM curation_items WHERE curation_run_id=? AND episode_id=? AND section=?",
            (run_id, episode_id, section),
        ).fetchall()
        if {int(row["id"]) for row in rows} != set(ids):
            raise InputValidationError(
                "items_reorder must include every item in the section exactly once"
            )
        connection.execute(
            "UPDATE curation_items SET item_order=item_order+1000000000 WHERE curation_run_id=? "
            "AND episode_id=? AND section=?",
            (run_id, episode_id, section),
        )
        for index, item_id in enumerate(ids):
            connection.execute(
                "UPDATE curation_items SET item_order=?, updated_revision=? WHERE id=?",
                (index, revision, item_id),
            )
        return len(ids)

    def _episode_create(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
        operation_index: int,
    ) -> int:
        title = _optional_text(operation.get("title"), "title", 300)
        state = _enum(
            operation.get("order_state"), {"confirmed", "provisional", "unknown"}, "order_state"
        )
        source = _enum(
            operation.get("order_source"), {"agent", "provisional", "unknown"}, "order_source"
        )
        evidence = _required_text(operation.get("evidence"), "evidence", 500)
        order = _optional_positive_id(operation.get("episode_order"), "episode_order")
        if state == "unknown" and order is not None:
            raise InputValidationError("unknown episode order must not carry an ordinal")
        cursor = connection.execute(
            """INSERT INTO curation_episodes (
                curation_run_id, episode_key, title, episode_order, order_state,
                order_evidence_json, source_article_parse_id, created_revision, updated_revision
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)""",
            (
                run_id,
                f"manual:{revision}:{operation_index}",
                title,
                order,
                state,
                _json_dumps({"source": source, "evidence": evidence}),
                revision,
                revision,
            ),
        )
        if cursor.lastrowid is None:
            raise WorkspaceError("SQLite did not return the inserted episode ID")
        return cursor.lastrowid

    def _episode_update(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> None:
        episode_id = _active_episode(connection, run_id, operation.get("episode_id"))
        fields: list[str] = []
        values: list[object] = []
        if "title" in operation:
            fields.append("title=?")
            values.append(_optional_text(operation.get("title"), "title", 300))
        if "order_state" in operation:
            state = _enum(
                operation.get("order_state"), {"confirmed", "provisional", "unknown"}, "order_state"
            )
            fields.append("order_state=?")
            values.append(state)
            if state == "unknown" and "episode_order" not in operation:
                fields.append("episode_order=NULL")
        if "episode_order" in operation:
            order = _optional_positive_id(operation.get("episode_order"), "episode_order")
            conflict = (
                connection.execute(
                    "SELECT 1 FROM curation_episodes WHERE curation_run_id=? AND episode_order=? "
                    "AND id!=? LIMIT 1",
                    (run_id, order, episode_id),
                ).fetchone()
                if order is not None
                else None
            )
            if conflict is not None:
                raise InputValidationError("episode_order is already used in this curation")
            fields.append("episode_order=?")
            values.append(order)
        if "evidence" in operation:
            source = _enum(
                operation.get("order_source"), {"agent", "provisional", "unknown"}, "order_source"
            )
            evidence = _required_text(operation.get("evidence"), "evidence", 500)
            state = _enum(
                operation.get("order_state", "provisional"),
                {"confirmed", "provisional", "unknown"},
                "order_state",
            )
            order = _optional_positive_id(operation.get("episode_order"), "episode_order")
            if state == "unknown" and order is not None:
                raise InputValidationError("unknown episode order must not carry an ordinal")
            fields.extend(["order_evidence_json=?", "order_state=?"])
            values.extend([_json_dumps({"source": source, "evidence": evidence}), state])
        if not fields:
            raise InputValidationError("episode_update requires title or ordering evidence")
        fields.append("updated_revision=?")
        values.extend([revision, episode_id, run_id])
        connection.execute(
            "UPDATE curation_episodes SET "
            + ", ".join(fields)
            + " WHERE id=? AND curation_run_id=?",
            values,
        )

    def _episodes_reorder(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> None:
        ids = _positive_ids(operation.get("episode_ids"), "episode_ids")
        rows = connection.execute(
            "SELECT id FROM curation_episodes WHERE curation_run_id=? "
            "AND merged_into_episode_id IS NULL",
            (run_id,),
        ).fetchall()
        if {int(row["id"]) for row in rows} != set(ids):
            raise InputValidationError(
                "episodes_reorder must include every active episode exactly once"
            )
        state = _enum(operation.get("order_state"), {"confirmed", "provisional"}, "order_state")
        source = _enum(
            operation.get("order_source"), {"agent", "saved_index", "provisional"}, "order_source"
        )
        evidence = _required_text(operation.get("evidence"), "evidence", 500)
        connection.execute(
            "UPDATE curation_episodes SET episode_order=NULL WHERE curation_run_id=? "
            "AND merged_into_episode_id IS NULL",
            (run_id,),
        )
        for index, episode_id in enumerate(ids, start=1):
            connection.execute(
                """UPDATE curation_episodes SET episode_order=?, order_state=?,
                      order_evidence_json=?, updated_revision=? WHERE id=? AND curation_run_id=?""",
                (
                    index,
                    state,
                    _json_dumps({"source": source, "evidence": evidence}),
                    revision,
                    episode_id,
                    run_id,
                ),
            )

    def _episode_split(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
        operation_index: int,
    ) -> int:
        source_episode = _active_episode(connection, run_id, operation.get("source_episode_id"))
        item_ids = _positive_ids(operation.get("item_ids"), "item_ids")
        rows = _items_by_ids(connection, run_id, item_ids)
        _require_exact_ids(rows, item_ids, "curation item")
        if any(int(row["episode_id"] or 0) != source_episode for row in rows):
            raise InputValidationError(
                "episode_split items must currently belong to source_episode_id"
            )
        new_episode = self._episode_create(
            connection,
            run_id,
            revision,
            {
                "title": operation.get("new_title"),
                "episode_order": operation.get("episode_order"),
                "order_state": operation.get("order_state", "provisional"),
                "order_source": operation.get("order_source", "agent"),
                "evidence": operation.get("evidence", "explicit episode split"),
            },
            operation_index,
        )
        self._move_ids_to_episode(connection, run_id, revision, item_ids, new_episode)
        article_ids = _optional_ids(operation.get("article_parse_ids"), "article_parse_ids")
        if article_ids:
            placeholders = ",".join("?" for _ in article_ids)
            attached = connection.execute(
                "SELECT article_parse_id FROM curation_episode_articles WHERE curation_run_id=? "
                "AND episode_id=? AND article_parse_id IN (" + placeholders + ")",
                (run_id, source_episode, *article_ids),
            ).fetchall()
            if {int(row["article_parse_id"]) for row in attached} != set(article_ids):
                raise InputValidationError(
                    "episode_split article_parse_ids must belong to source_episode_id"
                )
        for article_id in article_ids:
            connection.execute(
                "UPDATE curation_episode_articles SET episode_id=?, updated_revision=? "
                "WHERE curation_run_id=? AND episode_id=? AND article_parse_id=?",
                (new_episode, revision, run_id, source_episode, article_id),
            )
        return len(item_ids)

    def _episode_merge(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> int:
        source = _active_episode(connection, run_id, operation.get("source_episode_id"))
        target = _active_episode(connection, run_id, operation.get("target_episode_id"))
        if source == target:
            raise InputValidationError("source and target episodes must differ")
        reason = _required_text(operation.get("reason"), "reason", 500)
        rows = connection.execute(
            "SELECT id, section FROM curation_items WHERE curation_run_id=? AND episode_id=? "
            "ORDER BY section, item_order, id",
            (run_id, source),
        ).fetchall()
        moved = [int(row["id"]) for row in rows]
        self._move_ids_to_episode(connection, run_id, revision, tuple(moved), target)
        source_articles = connection.execute(
            "SELECT article_parse_id FROM curation_episode_articles WHERE curation_run_id=? "
            "AND episode_id=? ORDER BY article_order, article_parse_id",
            (run_id, source),
        ).fetchall()
        target_order = int(
            connection.execute(
                "SELECT COALESCE(MAX(article_order),-1)+1 FROM curation_episode_articles "
                "WHERE curation_run_id=? AND episode_id=?",
                (run_id, target),
            ).fetchone()[0]
        )
        for row in source_articles:
            connection.execute(
                "UPDATE curation_episode_articles SET episode_id=?, article_order=?, "
                "updated_revision=? WHERE curation_run_id=? AND article_parse_id=?",
                (target, target_order, revision, run_id, int(row["article_parse_id"])),
            )
            target_order += 1
        target_row = connection.execute(
            "SELECT episode_order FROM curation_episodes WHERE id=?", (target,)
        ).fetchone()
        order = _optional_int(target_row["episode_order"])
        connection.execute(
            "UPDATE curation_episodes SET merged_into_episode_id=?, episode_order=NULL, "
            "order_state='provisional', order_evidence_json=?, updated_revision=? "
            "WHERE id=? AND curation_run_id=?",
            (
                target,
                _json_dumps(
                    {"merged_into": target, "reason": reason, "target_episode_order": order}
                ),
                revision,
                source,
                run_id,
            ),
        )
        return len(moved)

    def _move_ids_to_episode(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        item_ids: Sequence[int],
        episode_id: int,
    ) -> None:
        positions: dict[str, int] = {}
        for section in ("main", "supplement", "none"):
            positions[section] = int(
                connection.execute(
                    "SELECT COALESCE(MAX(item_order),-1)+1 FROM curation_items "
                    "WHERE curation_run_id=? AND episode_id=? AND section=?",
                    (run_id, episode_id, section),
                ).fetchone()[0]
            )
        for item_id in item_ids:
            row = connection.execute(
                "SELECT section FROM curation_items WHERE id=? AND curation_run_id=?",
                (item_id, run_id),
            ).fetchone()
            if row is None:
                raise InputValidationError("curation item was not found in this curation")
            section = str(row["section"])
            connection.execute(
                "UPDATE curation_items SET episode_id=?, item_order=?, updated_revision=? "
                "WHERE id=? AND curation_run_id=?",
                (episode_id, positions[section], revision, item_id, run_id),
            )
            positions[section] += 1

    def _item_add_unlisted(
        self,
        connection: sqlite3.Connection,
        run: sqlite3.Row,
        revision: int,
        operation: Mapping[str, object],
    ) -> None:
        run_id = int(run["id"])
        class_post_id = _positive_id(
            operation.get("classification_post_id"), "classification_post_id"
        )
        episode_id = _active_episode(connection, run_id, operation.get("episode_id"))
        row = connection.execute(
            """SELECT pc.*, po.parse_id post_parse_id, po.ordinal post_ordinal,
                      po.body, po.body_state
               FROM post_classifications pc LEFT JOIN post_observations po
                 ON po.id=pc.selected_observation_id
               WHERE pc.id=? AND pc.classification_run_id=?""",
            (class_post_id, int(run["classification_run_id"])),
        ).fetchone()
        if row is None:
            raise InputValidationError("classification post was not found in this run")
        actor = _effective_actor(connection, run_id, class_post_id, row)
        if actor != "target_author" or str(row["listing_status"]) not in {"not_listed", "unknown"}:
            raise InputValidationError(
                "only an effective target-author unassigned post can be added"
            )
        if row["post_id"] is None or row["selected_observation_id"] is None or row["body"] is None:
            raise InputValidationError("unassigned post has no stable post observation")
        body = str(row["body"])
        digest = _sha256_text(body)
        if _required_text(operation.get("body_sha256"), "body_sha256", 64) != digest:
            raise InputValidationError("unassigned post body digest is stale")
        existing = connection.execute(
            "SELECT id FROM curation_items WHERE curation_run_id=? AND classification_post_id=?",
            (run_id, class_post_id),
        ).fetchone()
        if existing is not None:
            raise InputValidationError("classification post already has a curation item")
        section = _enum(operation.get("section"), {"main", "supplement"}, "section")
        role = _enum(
            operation.get("role"),
            {
                "candidate",
                "main",
                "title",
                "bonus",
                "correction",
                "setting",
                "notice",
                "chat",
                "other",
            },
            "role",
        )
        position = int(
            connection.execute(
                "SELECT COALESCE(MAX(item_order),-1)+1 FROM curation_items "
                "WHERE curation_run_id=? AND episode_id=? AND section=?",
                (run_id, episode_id, section),
            ).fetchone()[0]
        )
        connection.execute(
            """INSERT INTO curation_items (
                curation_run_id, classification_post_id, original_post_id, post_observation_id,
                post_parse_id, post_ordinal, source_body_sha256, episode_id, section, role,
                acceptance, item_order, reason, eligibility, updated_revision, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, 'explicit unlisted addition',
                'candidate', ?, ?)""",
            (
                run_id,
                class_post_id,
                int(row["post_id"]),
                int(row["selected_observation_id"]),
                int(row["post_parse_id"]),
                int(row["post_ordinal"]),
                digest,
                episode_id,
                section,
                role,
                position,
                revision,
                timestamp(),
            ),
        )

    def _item_spans_set(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> None:
        item_id = _positive_id(operation.get("item_id"), "item_id")
        item = _item_row(connection, run_id, item_id)
        body = _item_body(connection, item)
        digest = _sha256_text(body)
        if _required_text(operation.get("body_sha256"), "body_sha256", 64) != digest:
            raise InputValidationError("span body digest is stale")
        spans = _normalize_spans(operation.get("spans"), len(body))
        connection.execute("DELETE FROM curation_item_spans WHERE curation_item_id=?", (item_id,))
        connection.executemany(
            "INSERT INTO curation_item_spans "
            "(curation_item_id, ordinal, start_cp, end_cp, body_sha256) "
            "VALUES (?, ?, ?, ?, ?)",
            ((item_id, index, start, end, digest) for index, (start, end) in enumerate(spans, 1)),
        )
        connection.execute(
            "UPDATE curation_items SET source_body_sha256=?, updated_revision=? WHERE id=?",
            (digest, revision, item_id),
        )

    def _relation_add(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> None:
        source_id = _positive_id(operation.get("source_item_id"), "source_item_id")
        source = _item_row(connection, run_id, source_id)
        target_id = _optional_positive_id(operation.get("target_item_id"), "target_item_id")
        target_episode_id = _optional_positive_id(
            operation.get("target_episode_id"), "target_episode_id"
        )
        if target_id is None and target_episode_id is None:
            raise InputValidationError("relation requires target_item_id or target_episode_id")
        if target_id is not None:
            target = _item_row(connection, run_id, target_id)
            if source_id == target_id:
                raise InputValidationError("relation source and target must differ")
            target_episode_id = _optional_int(target["episode_id"])
        elif target_episode_id is not None:
            target_episode_id = _active_episode(connection, run_id, target_episode_id)
            target = None
        else:
            target = None
        relation_type = _enum(
            operation.get("relation_type"),
            {"correction", "supplement", "duplicate", "intro_reference"},
            "relation_type",
        )
        status = _enum(operation.get("status"), {"pending", "applied", "rejected"}, "status")
        reason = _required_text(operation.get("reason"), "reason", 500)
        evidence = _verify_relation_evidence(
            connection, run_id, operation.get("evidence_observation_ids")
        )
        target_sha: str | None = None
        start: int | None = None
        end: int | None = None
        replacement_kind: str | None = None
        replacement_text: str | None = None
        correction_fields_present = any(
            operation.get(field) is not None
            for field in (
                "target_body_sha256",
                "target_start_cp",
                "target_end_cp",
                "replacement_kind",
                "replacement_text",
            )
        )
        if relation_type == "correction" and (status == "applied" or correction_fields_present):
            if target is None:
                raise InputValidationError("a correction range requires a target item")
            target_body = _item_body(connection, target)
            target_sha = _required_text(
                operation.get("target_body_sha256"), "target_body_sha256", 64
            )
            if target_sha != _sha256_text(target_body):
                raise InputValidationError("correction target digest is stale")
            start = _positive_or_zero(operation.get("target_start_cp"), "target_start_cp")
            end = _positive_id(operation.get("target_end_cp"), "target_end_cp")
            if end > len(target_body) or start >= end:
                raise InputValidationError("correction target span is outside the source body")
            if target_id is None:
                raise InputValidationError("correction target item is missing")
            _require_span_coverage(connection, target_id, start, end)
            replacement_kind = _enum(
                operation.get("replacement_kind"), {"source_body", "literal"}, "replacement_kind"
            )
            if replacement_kind == "literal":
                replacement_text = _required_text(
                    operation.get("replacement_text"), "replacement_text", MAX_BODY_CHARS
                )
            elif source["post_observation_id"] is None:
                raise InputValidationError("source_body correction requires a source observation")
            _ensure_no_correction_overlap(connection, run_id, target_id, start, end)
        if relation_type == "correction" and status == "applied" and not correction_fields_present:
            raise InputValidationError("applied correction requires a target span and replacement")
        duplicate = connection.execute(
            """SELECT id FROM curation_relations WHERE curation_run_id=? AND source_item_id=?
               AND target_item_id IS ? AND target_episode_id IS ? AND relation_type=?""",
            (run_id, source_id, target_id, target_episode_id, relation_type),
        ).fetchone()
        if duplicate is not None:
            raise InputValidationError("this source and target relation already exists")
        connection.execute(
            """INSERT INTO curation_relations (
                curation_run_id, source_item_id, target_item_id, target_episode_id,
                relation_type, status, reason, evidence_json, source_body_sha256,
                target_body_sha256,
                target_start_cp, target_end_cp, replacement_kind, replacement_text,
                created_revision, updated_revision, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                source_id,
                target_id,
                target_episode_id,
                relation_type,
                status,
                reason,
                _json_dumps({"observation_ids": evidence}),
                None
                if source["post_observation_id"] is None
                else _sha256_text(_item_body(connection, source)),
                target_sha,
                start,
                end,
                replacement_kind,
                replacement_text,
                revision,
                revision,
                timestamp(),
            ),
        )
        if relation_type == "supplement" and status == "applied" and target_episode_id is not None:
            self._move_ids_to_episode(connection, run_id, revision, (source_id,), target_episode_id)
            position = int(
                connection.execute(
                    "SELECT COALESCE(MAX(item_order),-1)+1 FROM curation_items "
                    "WHERE curation_run_id=? AND episode_id=? AND section='supplement'",
                    (run_id, target_episode_id),
                ).fetchone()[0]
            )
            connection.execute(
                "UPDATE curation_items SET section='supplement', item_order=?, "
                "updated_revision=? WHERE id=?",
                (position, revision, source_id),
            )

    def _relation_status(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        revision: int,
        operation: Mapping[str, object],
    ) -> None:
        relation_id = _positive_id(operation.get("relation_id"), "relation_id")
        status = _enum(operation.get("status"), {"pending", "applied", "rejected"}, "status")
        row = connection.execute(
            "SELECT * FROM curation_relations WHERE id=? AND curation_run_id=?",
            (relation_id, run_id),
        ).fetchone()
        if row is None:
            raise InputValidationError("relation was not found in this curation")
        if str(row["relation_type"]) == "correction" and status == "applied":
            self._validate_stored_correction(connection, run_id, row)
        connection.execute(
            "UPDATE curation_relations SET status=?, updated_revision=? WHERE id=?",
            (status, revision, relation_id),
        )
        if str(row["relation_type"]) == "supplement" and status == "applied":
            episode_id = _optional_int(row["target_episode_id"])
            if episode_id is None and row["target_item_id"] is not None:
                target = _item_row(connection, run_id, int(row["target_item_id"]))
                episode_id = _optional_int(target["episode_id"])
            if episode_id is None:
                raise InputValidationError("applied supplement relation requires a target episode")
            self._move_ids_to_episode(
                connection, run_id, revision, (int(row["source_item_id"]),), episode_id
            )
            position = int(
                connection.execute(
                    "SELECT COALESCE(MAX(item_order),-1)+1 FROM curation_items "
                    "WHERE curation_run_id=? AND episode_id=? AND section='supplement'",
                    (run_id, episode_id),
                ).fetchone()[0]
            )
            connection.execute(
                "UPDATE curation_items SET section='supplement', item_order=?, "
                "updated_revision=? WHERE id=?",
                (position, revision, int(row["source_item_id"])),
            )

    def _author_override(
        self,
        connection: sqlite3.Connection,
        run: sqlite3.Row,
        revision: int,
        operation: Mapping[str, object],
        actor_label: str,
    ) -> None:
        run_id = int(run["id"])
        class_post_id = _positive_id(
            operation.get("classification_post_id"), "classification_post_id"
        )
        actor_status = _enum(
            operation.get("actor_status"),
            {"target_author", "other_author", "unknown"},
            "actor_status",
        )
        row = connection.execute(
            """SELECT pc.*, po.parse_id post_parse_id, po.ordinal post_ordinal, po.body,
                      po.body_state FROM post_classifications pc
               JOIN classification_post_observations cpo ON cpo.classification_post_id=pc.id
                 AND cpo.role='selected'
               JOIN post_observations po ON po.id=cpo.post_observation_id
               WHERE pc.id=? AND pc.classification_run_id=?
                 AND po.id=pc.selected_observation_id""",
            (class_post_id, int(run["classification_run_id"])),
        ).fetchone()
        if row is None or row["post_id"] is None:
            raise InputValidationError("author override target must have a selected stable post")
        body = str(row["body"])
        body_sha = _required_text(operation.get("body_sha256"), "body_sha256", 64)
        if body_sha != _sha256_text(body):
            raise InputValidationError("author override target digest is stale")
        evidence_ids = _verify_relation_evidence(
            connection, run_id, operation.get("evidence_observation_ids"), nonempty=True
        )
        reason = _required_text(operation.get("reason"), "reason", 500)
        label = _required_text(operation.get("actor_label", actor_label), "actor_label", 120)
        connection.execute(
            """INSERT INTO curation_author_overrides (
                curation_run_id, classification_post_id, original_post_id, post_observation_id,
                body_sha256, actor_status, evidence_observation_ids_json, reason, actor_label,
                revision, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                class_post_id,
                int(row["post_id"]),
                int(row["selected_observation_id"]),
                body_sha,
                actor_status,
                _json_dumps(evidence_ids),
                reason,
                label,
                revision,
                timestamp(),
            ),
        )
        if actor_status == "target_author" and str(row["listing_status"]) == "not_listed":
            exists = connection.execute(
                "SELECT 1 FROM curation_items WHERE curation_run_id=? AND classification_post_id=?",
                (run_id, class_post_id),
            ).fetchone()
            if exists is None:
                connection.execute(
                    """INSERT INTO curation_items (
                        curation_run_id, classification_post_id, original_post_id,
                        post_observation_id, post_parse_id, post_ordinal, source_body_sha256,
                        section, role, acceptance, item_order, reason, eligibility,
                        updated_revision, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'none', 'unassigned', 'pending', 0,
                        'scoped target-author attribution override', 'candidate', ?, ?)""",
                    (
                        run_id,
                        class_post_id,
                        int(row["post_id"]),
                        int(row["selected_observation_id"]),
                        int(row["post_parse_id"]),
                        int(row["post_ordinal"]),
                        body_sha,
                        revision,
                        timestamp(),
                    ),
                )

    def _validate_stored_correction(
        self, connection: sqlite3.Connection, run_id: int, relation: sqlite3.Row
    ) -> None:
        target_id = _optional_int(relation["target_item_id"])
        source_id = int(relation["source_item_id"])
        if target_id is None:
            raise InputValidationError("applied correction requires a target item")
        if any(
            relation[key] is None
            for key in (
                "target_body_sha256",
                "target_start_cp",
                "target_end_cp",
                "replacement_kind",
            )
        ):
            raise InputValidationError("pending correction has no complete replacement range")
        target = _item_row(connection, run_id, target_id)
        source = _item_row(connection, run_id, source_id)
        body = _item_body(connection, target)
        if _sha256_text(body) != str(relation["target_body_sha256"]):
            raise InputValidationError("correction target changed since the relation was recorded")
        start = int(relation["target_start_cp"])
        end = int(relation["target_end_cp"])
        if end > len(body) or start >= end:
            raise InputValidationError("correction target span is stale")
        _require_span_coverage(connection, target_id, start, end)
        _ensure_no_correction_overlap(
            connection, run_id, target_id, start, end, except_relation_id=int(relation["id"])
        )
        if str(relation["replacement_kind"]) == "source_body":
            source_body = _item_body(connection, source)
            if _sha256_text(source_body) != str(relation["source_body_sha256"]):
                raise InputValidationError(
                    "correction source changed since the relation was recorded"
                )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            yield connection


def _curation_row(
    connection: sqlite3.Connection, project_id: str, curation_run_id: int
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM curation_runs WHERE project_id=? AND id=?",
        (project_id, curation_run_id),
    ).fetchone()
    if row is None:
        raise InputValidationError("curation run was not found in this project")
    return cast(sqlite3.Row, row)


def _active_episode(connection: sqlite3.Connection, curation_run_id: int, value: object) -> int:
    episode_id = _positive_id(value, "episode_id")
    row = connection.execute(
        "SELECT 1 FROM curation_episodes WHERE id=? AND curation_run_id=? "
        "AND merged_into_episode_id IS NULL",
        (episode_id, curation_run_id),
    ).fetchone()
    if row is None:
        raise InputValidationError("episode is not active in this curation")
    return episode_id


def _items_by_ids(
    connection: sqlite3.Connection, curation_run_id: int, ids: Sequence[int]
) -> list[sqlite3.Row]:
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    return connection.execute(
        "SELECT id, original_post_id, episode_id, section, role, acceptance "
        "FROM curation_items WHERE curation_run_id=? AND id IN (" + placeholders + ")",
        (curation_run_id, *ids),
    ).fetchall()


def _item_row(connection: sqlite3.Connection, curation_run_id: int, item_id: int) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM curation_items WHERE id=? AND curation_run_id=?",
        (item_id, curation_run_id),
    ).fetchone()
    if row is None:
        raise InputValidationError("curation item was not found in this curation")
    return cast(sqlite3.Row, row)


def _item_body(connection: sqlite3.Connection, item: sqlite3.Row) -> str:
    observation_id = _optional_int(item["post_observation_id"])
    post_id = _optional_int(item["original_post_id"])
    if observation_id is None or post_id is None:
        raise InputValidationError("curation item has no stable original observation")
    row = connection.execute(
        "SELECT body, body_state FROM post_observations WHERE id=? AND post_id=?",
        (observation_id, post_id),
    ).fetchone()
    if row is None or str(row["body_state"]) not in {"present", "empty"}:
        raise InputValidationError("curation item source body is missing or unavailable")
    body = str(row["body"])
    expected = _optional_string(item["source_body_sha256"])
    if expected is not None and expected != _sha256_text(body):
        raise InputValidationError("curation item source body changed since it was referenced")
    return body


def _normalize_spans(value: object, body_length: int) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, list) or len(value) > 100:
        raise InputValidationError("spans must be an array of at most 100 ranges")
    spans: list[tuple[int, int]] = []
    previous_end = -1
    for entry in value:
        if not isinstance(entry, Mapping) or set(entry) != {"start_cp", "end_cp"}:
            raise InputValidationError("each span requires only start_cp and end_cp")
        start = _positive_or_zero(entry["start_cp"], "start_cp")
        end = _positive_id(entry["end_cp"], "end_cp")
        if start < previous_end or start >= end or end > body_length:
            raise InputValidationError(
                "spans must be ordered, non-overlapping, and within the body"
            )
        spans.append((start, end))
        previous_end = end
    return tuple(spans)


def _require_span_coverage(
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


def _ensure_no_correction_overlap(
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


def _verify_relation_evidence(
    connection: sqlite3.Connection,
    curation_run_id: int,
    value: object,
    *,
    nonempty: bool = False,
) -> tuple[int, ...]:
    if value is None:
        ids: tuple[int, ...] = ()
    else:
        ids = _positive_ids(value, "evidence_observation_ids", allow_empty=True)
    if nonempty and not ids:
        raise InputValidationError("evidence_observation_ids must not be empty")
    if len(ids) > 50:
        raise InputValidationError("evidence_observation_ids accepts at most 50 IDs")
    run = connection.execute(
        """SELECT original_thread_parse_ids_json FROM classification_runs cr
           JOIN curation_runs c ON c.classification_run_id=cr.id WHERE c.id=?""",
        (curation_run_id,),
    ).fetchone()
    if run is None:
        raise InputValidationError("curation classification run was not found")
    parse_ids = set(_json_ints(str(run["original_thread_parse_ids_json"])))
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


def _effective_actor(
    connection: sqlite3.Connection, curation_run_id: int, class_post_id: int, row: sqlite3.Row
) -> str:
    actor, _ = _effective_actor_with_stale(connection, curation_run_id, class_post_id, row)
    return actor or "unknown"


def _effective_actor_with_stale(
    connection: sqlite3.Connection, curation_run_id: int, class_post_id: int, row: sqlite3.Row
) -> tuple[str | None, bool]:
    keys = set(row.keys())
    base = _optional_string(
        row["actor_status_i4a"]
        if "actor_status_i4a" in keys
        else row["actor_status"]
        if "actor_status" in keys
        else None
    )
    override = connection.execute(
        """SELECT actor_status, original_post_id, post_observation_id, body_sha256
           FROM curation_author_overrides WHERE curation_run_id=? AND classification_post_id=?
           ORDER BY revision DESC, id DESC LIMIT 1""",
        (curation_run_id, class_post_id),
    ).fetchone()
    if override is None:
        return base, False
    target_post = _optional_int(
        row["original_post_id"]
        if "original_post_id" in keys
        else row["post_id"]
        if "post_id" in keys
        else None
    )
    current = connection.execute(
        "SELECT body, post_id FROM post_observations WHERE id=?",
        (int(override["post_observation_id"]),),
    ).fetchone()
    stale = (
        current is None
        or int(current["post_id"]) != int(override["original_post_id"])
        or (target_post is not None and int(override["original_post_id"]) != target_post)
        or _sha256_text(str(current["body"])) != str(override["body_sha256"])
    )
    return (base if stale else str(override["actor_status"])), stale
