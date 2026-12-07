"""SQLite persistence for exact author identities and immutable I4-A snapshots."""

import hashlib
import json
import sqlite3
from dataclasses import replace
from typing import cast

from aaarchive.classification.models import (
    Acceptance,
    ActiveMatchDecision,
    ActorStatus,
    ArticleCoverage,
    AuthorCapAlias,
    AuthorIdentity,
    ClassificationInput,
    ClassificationListingCandidateReference,
    ClassificationObservationReference,
    ClassificationOrigin,
    ClassificationPlan,
    ClassificationPost,
    ClassificationPostDetail,
    ClassificationRun,
    ClassificationRunSummary,
    ConfiguredBy,
    Decision,
    ListedPostRecord,
    ListingStatus,
    MatchCandidateRecord,
    MechanicalStatus,
    OriginalObservation,
    ParseFingerprint,
    PostKind,
    RunArticleReference,
    RunStatus,
    SelectedMatchRun,
    WorkBelonging,
)
from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.discovery.models import SearchPage
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace, timestamp

_SQLITE_SAFE_ID_BATCH_SIZE = 900


class ClassificationRepository:
    """Load explicit I3 evidence and persist/read immutable classification runs."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def create_author_identity(
        self,
        *,
        label: str,
        trip_aliases: tuple[str, ...],
        cap_aliases: tuple[AuthorCapAlias, ...],
        configured_by: str,
        evidence: str,
    ) -> AuthorIdentity:
        fingerprint = _sha256_json(
            {
                "label": label,
                "configured_by": configured_by,
                "evidence": evidence,
                "trip_aliases": sorted(trip_aliases),
                "cap_aliases": sorted(
                    (
                        alias.provider,
                        alias.board_key,
                        alias.exact_name,
                        alias.evidence.strip(),
                    )
                    for alias in cap_aliases
                ),
            }
        )
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                row = connection.execute(
                    "SELECT * FROM author_identities "
                    "WHERE project_id = ? AND config_fingerprint = ?",
                    (self.workspace.project.id, fingerprint),
                ).fetchone()
                reused = row is not None
                if row is None:
                    cursor = connection.execute(
                        """INSERT INTO author_identities (
                            project_id, label, configured_by, evidence, config_fingerprint,
                            created_at
                        ) VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            self.workspace.project.id,
                            label,
                            configured_by,
                            evidence,
                            fingerprint,
                            timestamp(),
                        ),
                    )
                    if cursor.lastrowid is None:
                        raise WorkspaceError("author identity could not be created")
                    identity_id = int(cursor.lastrowid)
                    connection.executemany(
                        """INSERT INTO author_identity_aliases (
                            author_identity_id, ordinal, kind, exact_value
                        ) VALUES (?, ?, 'trip', ?)""",
                        (
                            (identity_id, ordinal, trip)
                            for ordinal, trip in enumerate(trip_aliases, start=1)
                        ),
                    )
                    connection.executemany(
                        """INSERT INTO author_identity_cap_aliases (
                            author_identity_id, ordinal, provider, board_key, exact_name, evidence
                        ) VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            (
                                identity_id,
                                ordinal,
                                alias.provider,
                                alias.board_key,
                                alias.exact_name,
                                alias.evidence.strip(),
                            )
                            for ordinal, alias in enumerate(
                                sorted(
                                    cap_aliases,
                                    key=lambda item: (
                                        item.provider,
                                        item.board_key,
                                        item.exact_name,
                                    ),
                                ),
                                start=1,
                            )
                        ),
                    )
                    row = connection.execute(
                        "SELECT * FROM author_identities WHERE id = ?", (identity_id,)
                    ).fetchone()
                if row is None:
                    raise WorkspaceError("author identity could not be read back")
                return replace(
                    self._identity_from_row(connection, row),
                    reused=reused,
                )

    def get_author_identity(self, identity_id: int) -> AuthorIdentity | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                "SELECT * FROM author_identities WHERE project_id = ? AND id = ?",
                (self.workspace.project.id, identity_id),
            ).fetchone()
            return None if row is None else self._identity_from_row(connection, row)

    def list_author_identities(self, *, limit: int, offset: int) -> SearchPage[AuthorIdentity]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM author_identities WHERE project_id = ?",
                    (self.workspace.project.id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                "SELECT * FROM author_identities WHERE project_id = ? ORDER BY id LIMIT ? OFFSET ?",
                (self.workspace.project.id, limit, offset),
            ).fetchall()
            items = tuple(self._identity_from_row(connection, row) for row in rows)
        return SearchPage(total, limit, offset, items)

    def load_input(
        self,
        *,
        author_identity_id: int,
        thread_parse_ids: tuple[int, ...],
        article_parse_ids: tuple[int, ...],
        selected_match_run_ids: tuple[int, ...],
        article_coverage: ArticleCoverage,
    ) -> ClassificationInput:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            identity_row = connection.execute(
                "SELECT * FROM author_identities WHERE project_id = ? AND id = ?",
                (self.workspace.project.id, author_identity_id),
            ).fetchone()
            if identity_row is None:
                raise InputValidationError("author identity was not found in this project")
            identity = self._identity_from_row(connection, identity_row)

            thread_parses = self._load_parses(connection, thread_parse_ids, "thread")
            article_parses = self._load_parses(connection, article_parse_ids, "aggregator_article")
            selected_runs = self._load_match_runs(
                connection, article_parse_ids, selected_match_run_ids
            )
            selected_thread_set = set(thread_parse_ids)
            for run in selected_runs:
                if not set(run.candidate_parse_ids).issubset(selected_thread_set):
                    raise InputValidationError(
                        f"match run {run.id} includes candidate parses outside the selected set"
                    )
                invalid_candidates = [
                    parse_id
                    for parse_id in run.candidate_parse_ids
                    if parse_id not in {item.id for item in thread_parses}
                ]
                if invalid_candidates:
                    raise InputValidationError(
                        f"match run {run.id} candidate parse is not a usable thread parse"
                    )

            observations = self._load_observations(connection, thread_parse_ids)
            observation_by_id = {item.id: item for item in observations}
            listed_posts = self._load_listed_posts(connection, article_parse_ids)
            candidates, decisions = self._load_candidates(
                connection,
                selected_runs,
                listed_posts,
                observation_by_id,
                selected_thread_set,
            )
        return ClassificationInput(
            self.workspace.project.id,
            identity,
            article_coverage,
            thread_parses,
            article_parses,
            selected_runs,
            observations,
            listed_posts,
            candidates,
            decisions,
        )

    def save_run(
        self,
        *,
        value: ClassificationInput,
        plan: ClassificationPlan,
        input_fingerprint: str,
        active_decisions_fingerprint: str,
        rules_version: str,
    ) -> ClassificationRun:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                existing = connection.execute(
                    "SELECT * FROM classification_runs "
                    "WHERE project_id = ? AND input_fingerprint = ?",
                    (self.workspace.project.id, input_fingerprint),
                ).fetchone()
                if existing is not None:
                    return replace(self._run_from_row(existing, connection), reused=True)
                created_at = timestamp()
                cursor = connection.execute(
                    """INSERT INTO classification_runs (
                        project_id, author_identity_id, input_fingerprint, rules_version,
                        article_coverage, original_thread_parse_ids_json, article_parse_ids_json,
                        selected_match_run_ids_json, active_decisions_fingerprint, status,
                        summary_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        self.workspace.project.id,
                        value.identity.id,
                        input_fingerprint,
                        rules_version,
                        value.article_coverage,
                        _json(tuple(item.id for item in value.thread_parses)),
                        _json(tuple(item.id for item in value.article_parses)),
                        _json(tuple(item.id for item in value.match_runs)),
                        active_decisions_fingerprint,
                        plan.status,
                        _json(plan.summary),
                        created_at,
                    ),
                )
                if cursor.lastrowid is None:
                    raise WorkspaceError("classification run could not be created")
                run_id = int(cursor.lastrowid)
                for article in plan.articles:
                    connection.execute(
                        """INSERT INTO classification_run_articles (
                            classification_run_id, article_parse_id, match_run_id,
                            match_run_fingerprint, active_decisions_fingerprint
                        ) VALUES (?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            article.article_parse_id,
                            article.match_run_id,
                            article.match_run_fingerprint,
                            article.active_decisions_fingerprint,
                        ),
                    )

                post_id_by_subject: dict[str, int] = {}
                for post in plan.posts:
                    post_cursor = connection.execute(
                        """INSERT INTO post_classifications (
                            classification_run_id, subject_key, post_id, selected_observation_id,
                            actor_status, actor_origin, actor_reason, listing_status,
                            listing_origin, listing_reason, work_belonging, work_origin,
                            work_reason, post_kind, post_kind_origin, kind_reason, acceptance,
                            acceptance_origin, acceptance_reason, hold_reason, evidence_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            post.subject_key,
                            post.post_id,
                            post.selected_observation_id,
                            post.actor_status,
                            post.actor_origin,
                            post.actor_reason,
                            post.listing_status,
                            post.listing_origin,
                            post.listing_reason,
                            post.work_belonging,
                            post.work_origin,
                            post.work_reason,
                            post.post_kind,
                            post.post_kind_origin,
                            post.kind_reason,
                            post.acceptance,
                            post.acceptance_origin,
                            post.acceptance_reason,
                            post.hold_reason,
                            _json(post.evidence),
                        ),
                    )
                    if post_cursor.lastrowid is None:
                        raise WorkspaceError("classification post could not be created")
                    class_post_id = int(post_cursor.lastrowid)
                    post_id_by_subject[post.subject_key] = class_post_id
                    connection.executemany(
                        """INSERT INTO classification_post_observations (
                            classification_post_id, post_observation_id, role, selection_reason
                        ) VALUES (?, ?, ?, ?)""",
                        (
                            (
                                class_post_id,
                                observation.post_observation_id,
                                observation.role,
                                observation.selection_reason,
                            )
                            for observation in post.observations
                        ),
                    )

                now = timestamp()
                for item in plan.listed_items:
                    listed_class_post_id = (
                        None
                        if item.subject_key is None or item.resolution_status != "linked"
                        else post_id_by_subject[item.subject_key]
                    )
                    item_cursor = connection.execute(
                        """INSERT INTO classification_listed_items (
                            classification_run_id, article_parse_id, listed_post_id,
                            listed_ordinal, match_run_id, match_candidate_id,
                            classification_post_id, original_post_id,
                            original_post_observation_id, resolution_status, reason_code,
                            candidate_ids_json, evidence_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            item.article_parse_id,
                            item.listed_post_id,
                            item.listed_ordinal,
                            item.match_run_id,
                            item.match_candidate_id,
                            listed_class_post_id,
                            item.original_post_id if listed_class_post_id is not None else None,
                            item.original_post_observation_id
                            if listed_class_post_id is not None
                            else None,
                            item.resolution_status,
                            item.reason_code,
                            _json(item.candidate_ids),
                            _json(item.evidence),
                            now,
                        ),
                    )
                    if item_cursor.lastrowid is None:
                        raise WorkspaceError("classification listing item could not be created")
                    listed_item_id = int(item_cursor.lastrowid)
                    connection.executemany(
                        """INSERT INTO classification_listed_candidates (
                            classification_listed_item_id, match_candidate_id,
                            classification_post_id, original_post_id,
                            original_post_observation_id, mechanical_status, candidate_role,
                            active_decision, evidence_conflict
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            (
                                listed_item_id,
                                candidate.match_candidate_id,
                                None
                                if candidate.subject_key is None
                                else post_id_by_subject.get(candidate.subject_key),
                                candidate.original_post_id,
                                candidate.original_post_observation_id,
                                candidate.mechanical_status,
                                candidate.candidate_role,
                                candidate.active_decision,
                                int(candidate.evidence_conflict),
                            )
                            for candidate in item.candidates
                        ),
                    )
                row = connection.execute(
                    "SELECT * FROM classification_runs WHERE id = ?", (run_id,)
                ).fetchone()
                if row is None:
                    raise WorkspaceError("classification run could not be read back")
                return self._run_from_row(row, connection)

    def get_run(self, run_id: int) -> ClassificationRun | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                "SELECT * FROM classification_runs WHERE project_id = ? AND id = ?",
                (self.workspace.project.id, run_id),
            ).fetchone()
            result = None if row is None else self._run_from_row(row, connection)
        return result

    def list_runs(self, *, limit: int, offset: int) -> SearchPage[ClassificationRunSummary]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM classification_runs WHERE project_id = ?",
                    (self.workspace.project.id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                "SELECT * FROM classification_runs WHERE project_id = ? "
                "ORDER BY id DESC LIMIT ? OFFSET ?",
                (self.workspace.project.id, limit, offset),
            ).fetchall()
        items = tuple(self._summary_from_row(row) for row in rows)
        return SearchPage(total, limit, offset, items)

    def list_posts(
        self,
        run_id: int,
        *,
        limit: int,
        offset: int,
        actor_status: str | None,
        listing_status: str | None,
        work_belonging: str | None,
        post_kind: str | None,
        acceptance: str | None,
    ) -> SearchPage[ClassificationPost]:
        filters = (
            ("p.actor_status", actor_status),
            ("p.listing_status", listing_status),
            ("p.work_belonging", work_belonging),
            ("p.post_kind", post_kind),
            ("p.acceptance", acceptance),
        )
        where = ["r.project_id = ?", "p.classification_run_id = ?"]
        params: list[object] = [self.workspace.project.id, run_id]
        for column, value in filters:
            if value is not None:
                where.append(f"{column} = ?")
                params.append(value)
        predicate = " AND ".join(where)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    """SELECT COUNT(*) FROM post_classifications AS p
                       JOIN classification_runs AS r ON r.id = p.classification_run_id
                       WHERE """
                    + predicate,
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                """SELECT p.*, po.parse_id AS source_parse_id, po.ordinal AS source_ordinal,
                          po.original_number, b.provider, b.board_key, t.thread_key,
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
                   LEFT JOIN post_observations AS po ON po.id = p.selected_observation_id
                   LEFT JOIN thread_observations AS thobs ON thobs.id = (
                       SELECT MIN(thobs2.id) FROM thread_observations AS thobs2
                       WHERE thobs2.parse_id = po.parse_id
                   )
                   LEFT JOIN threads AS t ON t.id = thobs.thread_id
                   LEFT JOIN boards AS b ON b.id = t.board_id
                   WHERE """
                + predicate
                + " ORDER BY COALESCE(p.post_id, p.id), p.id LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = tuple(self._post_from_row(row) for row in rows)
        return SearchPage(total, limit, offset, items)

    def get_post(
        self,
        run_id: int,
        classification_post_id: int,
        *,
        listing_limit: int,
        listing_offset: int,
        observation_limit: int,
        observation_offset: int,
    ) -> ClassificationPostDetail | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                """SELECT p.*, po.parse_id AS source_parse_id, po.ordinal AS source_ordinal,
                          po.original_number, b.provider, b.board_key, t.thread_key,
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
                   LEFT JOIN post_observations AS po ON po.id = p.selected_observation_id
                   LEFT JOIN thread_observations AS thobs ON thobs.id = (
                       SELECT MIN(thobs2.id) FROM thread_observations AS thobs2
                       WHERE thobs2.parse_id = po.parse_id
                   )
                   LEFT JOIN threads AS t ON t.id = thobs.thread_id
                   LEFT JOIN boards AS b ON b.id = t.board_id
                   WHERE r.project_id = ? AND p.classification_run_id = ? AND p.id = ?""",
                (self.workspace.project.id, run_id, classification_post_id),
            ).fetchone()
            if row is None:
                return None
            post = self._post_from_row(row)
            observation_total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM classification_post_observations "
                    "WHERE classification_post_id = ?",
                    (classification_post_id,),
                ).fetchone()[0]
            )
            observation_rows = connection.execute(
                """SELECT c.post_observation_id, po.parse_id, po.ordinal, c.role,
                          c.selection_reason
                   FROM classification_post_observations AS c
                   JOIN post_observations AS po ON po.id = c.post_observation_id
                   WHERE c.classification_post_id = ?
                   ORDER BY CASE c.role WHEN 'selected' THEN 0 ELSE 1 END, po.parse_id, po.id
                   LIMIT ? OFFSET ?""",
                (classification_post_id, observation_limit, observation_offset),
            ).fetchall()
            listing_total = int(
                connection.execute(
                    """SELECT COUNT(*) FROM classification_listed_candidates AS c
                       JOIN classification_listed_items AS li
                         ON li.id = c.classification_listed_item_id
                       WHERE c.classification_post_id = ?""",
                    (classification_post_id,),
                ).fetchone()[0]
            )
            listing_rows = connection.execute(
                """SELECT li.id AS classification_listed_item_id, li.article_parse_id,
                          li.listed_post_id, li.listed_ordinal, li.match_run_id,
                          c.match_candidate_id, c.original_post_id,
                          c.original_post_observation_id, c.mechanical_status,
                          c.candidate_role, c.active_decision, c.evidence_conflict,
                          li.resolution_status, li.reason_code
                   FROM classification_listed_candidates AS c
                   JOIN classification_listed_items AS li
                     ON li.id = c.classification_listed_item_id
                   WHERE c.classification_post_id = ?
                   ORDER BY li.article_parse_id, li.listed_ordinal, c.match_candidate_id
                   LIMIT ? OFFSET ?""",
                (classification_post_id, listing_limit, listing_offset),
            ).fetchall()
        observation_items = tuple(
            ClassificationObservationReference(
                int(item["post_observation_id"]),
                int(item["parse_id"]),
                int(item["ordinal"]),
                str(item["role"]),
                str(item["selection_reason"]),
            )
            for item in observation_rows
        )
        listing_items = tuple(
            ClassificationListingCandidateReference(
                int(item["classification_listed_item_id"]),
                int(item["article_parse_id"]),
                int(item["listed_post_id"]),
                int(item["listed_ordinal"]),
                int(item["match_run_id"]),
                int(item["match_candidate_id"]),
                _optional_int(item["original_post_id"]),
                _optional_int(item["original_post_observation_id"]),
                cast(MechanicalStatus, str(item["mechanical_status"])),
                str(item["candidate_role"]),
                cast(Decision | None, _optional_string(item["active_decision"])),
                bool(item["evidence_conflict"]),
                str(item["resolution_status"]),
                str(item["reason_code"]),
            )
            for item in listing_rows
        )
        return ClassificationPostDetail(
            post,
            SearchPage(observation_total, observation_limit, observation_offset, observation_items),
            SearchPage(listing_total, listing_limit, listing_offset, listing_items),
        )

    def _load_parses(
        self, connection: sqlite3.Connection, parse_ids: tuple[int, ...], expected_kind: str
    ) -> tuple[ParseFingerprint, ...]:
        rows: list[sqlite3.Row] = []
        for batch in _id_batches(parse_ids):
            placeholders = ",".join("?" for _ in batch)
            rows.extend(
                connection.execute(
                    f"""SELECT p.id, p.page_kind, p.status, p.input_fingerprint
                        FROM parse_records AS p JOIN fetch_records AS f ON f.id = p.fetch_id
                        WHERE f.project_id = ? AND p.id IN ({placeholders})""",
                    (self.workspace.project.id, *batch),
                ).fetchall()
            )
        by_id = {int(row["id"]): row for row in rows}
        if len(by_id) != len(parse_ids):
            missing = [parse_id for parse_id in parse_ids if parse_id not in by_id]
            raise InputValidationError(f"parse record {missing[0]} was not found in this project")
        results: list[ParseFingerprint] = []
        for parse_id in parse_ids:
            row = by_id[parse_id]
            page_kind = str(row["page_kind"])
            status = str(row["status"])
            if page_kind != expected_kind:
                raise InputValidationError(
                    f"parse record {parse_id} must have page kind {expected_kind}"
                )
            if status not in {"succeeded", "partial"}:
                raise InputValidationError(
                    f"parse record {parse_id} status {status} cannot be classified"
                )
            results.append(
                ParseFingerprint(
                    parse_id,
                    page_kind,
                    status,
                    str(row["input_fingerprint"]),
                )
            )
        return tuple(results)

    def _load_match_runs(
        self,
        connection: sqlite3.Connection,
        article_parse_ids: tuple[int, ...],
        match_run_ids: tuple[int, ...],
    ) -> tuple[SelectedMatchRun, ...]:
        rows: list[sqlite3.Row] = []
        for batch in _id_batches(match_run_ids):
            placeholders = ",".join("?" for _ in batch)
            rows.extend(
                connection.execute(
                    f"SELECT * FROM match_runs WHERE project_id = ? AND id IN ({placeholders})",
                    (self.workspace.project.id, *batch),
                ).fetchall()
            )
        by_id = {int(row["id"]): row for row in rows}
        if len(by_id) != len(match_run_ids):
            missing = [run_id for run_id in match_run_ids if run_id not in by_id]
            raise InputValidationError(f"match run {missing[0]} was not found in this project")
        result: list[SelectedMatchRun] = []
        seen_articles: set[int] = set()
        for run_id in match_run_ids:
            row = by_id[run_id]
            article_id = int(row["article_parse_id"])
            if article_id not in article_parse_ids or article_id in seen_articles:
                raise InputValidationError("each selected article parse must map to one match run")
            seen_articles.add(article_id)
            status = str(row["status"])
            if status not in {"succeeded", "partial"}:
                raise InputValidationError(f"match run {run_id} status {status} cannot be used")
            parse_ids = _json_int_tuple(str(row["candidate_parse_ids_json"]), "candidate parse IDs")
            result.append(
                SelectedMatchRun(
                    run_id,
                    article_id,
                    parse_ids,
                    str(row["rules_revision"]),
                    str(row["input_fingerprint"]),
                    status,
                )
            )
        if seen_articles != set(article_parse_ids):
            raise InputValidationError("each selected article parse must map to one match run")
        return tuple(result)

    def _load_observations(
        self, connection: sqlite3.Connection, parse_ids: tuple[int, ...]
    ) -> tuple[OriginalObservation, ...]:
        placeholders = ",".join("?" for _ in parse_ids)
        rows = connection.execute(
            f"""SELECT po.id, po.parse_id, po.post_id, tobs.thread_id, b.provider,
                       b.board_key, t.thread_key, po.ordinal, po.original_number,
                       po.trip, po.name_raw, po.uid, po.datetime_raw, po.body,
                       po.body_state, po.deleted
                FROM post_observations AS po
                JOIN parse_records AS p ON p.id = po.parse_id
                JOIN fetch_records AS f ON f.id = p.fetch_id
                LEFT JOIN thread_observations AS tobs ON tobs.id = (
                    SELECT MIN(tobs2.id) FROM thread_observations AS tobs2
                    WHERE tobs2.parse_id = po.parse_id
                )
                LEFT JOIN threads AS t ON t.id = tobs.thread_id
                LEFT JOIN boards AS b ON b.id = t.board_id
                WHERE f.project_id = ? AND po.parse_id IN ({placeholders})
                ORDER BY po.parse_id, po.ordinal, po.id""",
            (self.workspace.project.id, *parse_ids),
        ).fetchall()
        return tuple(
            OriginalObservation(
                int(row["id"]),
                int(row["parse_id"]),
                _optional_int(row["post_id"]),
                _optional_int(row["thread_id"]),
                _optional_string(row["provider"]),
                _optional_string(row["board_key"]),
                _optional_string(row["thread_key"]),
                int(row["ordinal"]),
                _optional_int(row["original_number"]),
                _optional_string(row["trip"]),
                _optional_string(row["name_raw"]),
                _optional_string(row["uid"]),
                _optional_string(row["datetime_raw"]),
                str(row["body"]),
                str(row["body_state"]),
                bool(row["deleted"]),
            )
            for row in rows
        )

    def _load_listed_posts(
        self, connection: sqlite3.Connection, parse_ids: tuple[int, ...]
    ) -> tuple[ListedPostRecord, ...]:
        rows: list[sqlite3.Row] = []
        for batch in _id_batches(parse_ids):
            placeholders = ",".join("?" for _ in batch)
            rows.extend(
                connection.execute(
                    f"""SELECT lp.id, lp.parse_id, lp.ordinal FROM listed_posts AS lp
                        JOIN parse_records AS p ON p.id = lp.parse_id
                        JOIN fetch_records AS f ON f.id = p.fetch_id
                        WHERE f.project_id = ? AND lp.parse_id IN ({placeholders})""",
                    (self.workspace.project.id, *batch),
                ).fetchall()
            )
        rows.sort(key=lambda row: (int(row["parse_id"]), int(row["ordinal"]), int(row["id"])))
        return tuple(
            ListedPostRecord(int(row["id"]), int(row["parse_id"]), int(row["ordinal"]))
            for row in rows
        )

    def _load_candidates(
        self,
        connection: sqlite3.Connection,
        runs: tuple[SelectedMatchRun, ...],
        listed_posts: tuple[ListedPostRecord, ...],
        observations: dict[int, OriginalObservation],
        selected_thread_ids: set[int],
    ) -> tuple[tuple[MatchCandidateRecord, ...], tuple[ActiveMatchDecision, ...]]:
        run_ids = tuple(item.id for item in runs)
        listed_by_id = {item.id: item for item in listed_posts}
        run_by_id = {item.id: item for item in runs}
        rows: list[sqlite3.Row] = []
        for batch in _id_batches(run_ids):
            placeholders = ",".join("?" for _ in batch)
            rows.extend(
                connection.execute(
                    f"SELECT * FROM match_candidates WHERE match_run_id IN ({placeholders})",
                    batch,
                ).fetchall()
            )
        rows.sort(
            key=lambda row: (
                int(row["match_run_id"]),
                int(row["listed_post_id"]),
                int(row["id"]),
            )
        )
        candidate_ids = tuple(int(row["id"]) for row in rows)
        decision_by_candidate: dict[int, ActiveMatchDecision] = {}
        if candidate_ids:
            decision_rows: list[sqlite3.Row] = []
            for batch in _id_batches(run_ids):
                run_placeholders = ",".join("?" for _ in batch)
                decision_rows.extend(
                    connection.execute(
                        """SELECT d.* FROM match_decisions AS d
                           JOIN match_candidates AS c ON c.id = d.match_candidate_id
                           JOIN match_runs AS r ON r.id = c.match_run_id
                           WHERE r.project_id = ? AND c.match_run_id IN ("""
                        + run_placeholders
                        + ")",
                        (self.workspace.project.id, *batch),
                    ).fetchall()
                )
            decision_rows.sort(
                key=lambda row: (int(row["match_candidate_id"]), int(row["revision"]))
            )
            for row in decision_rows:
                candidate_id = int(row["match_candidate_id"])
                decision_by_candidate[candidate_id] = ActiveMatchDecision(
                    candidate_id,
                    int(row["id"]),
                    cast(Decision, str(row["decision"])),
                    str(row["actor"]),
                    int(row["revision"]),
                )

        result: list[MatchCandidateRecord] = []
        for row in rows:
            candidate_id = int(row["id"])
            run_id = int(row["match_run_id"])
            listed_id = int(row["listed_post_id"])
            observation_id = _optional_int(row["post_observation_id"])
            listed = listed_by_id.get(listed_id)
            if listed is None or listed.parse_id != run_by_id[run_id].article_parse_id:
                raise InputValidationError(
                    f"match candidate {candidate_id} refers to a different article parse"
                )
            observation = observations.get(observation_id) if observation_id is not None else None
            if observation_id is not None and observation is None:
                # A candidate must not smuggle in a source observation outside the explicit set.
                raise InputValidationError(
                    f"match candidate {candidate_id} refers outside the selected thread parse set"
                )
            evidence = _json_object(str(row["evidence_json"]), "match candidate evidence")
            run_parse_ids = set(run_by_id[run_id].candidate_parse_ids)
            evidence_valid = _candidate_evidence_is_valid(
                evidence,
                observation,
                observations,
                selected_thread_ids,
                run_parse_ids,
            )
            result.append(
                MatchCandidateRecord(
                    candidate_id,
                    run_id,
                    listed_id,
                    observation_id,
                    None if observation is None else observation.post_id,
                    None if observation is None else observation.parse_id,
                    cast(MechanicalStatus, str(row["mechanical_status"])),
                    evidence,
                    evidence_valid,
                    decision_by_candidate.get(candidate_id),
                )
            )
        decisions = tuple(decision_by_candidate[key] for key in sorted(decision_by_candidate))
        return tuple(result), decisions

    def _identity_from_row(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> AuthorIdentity:
        aliases = connection.execute(
            "SELECT exact_value FROM author_identity_aliases "
            "WHERE author_identity_id = ? ORDER BY ordinal",
            (int(row["id"]),),
        ).fetchall()
        cap_aliases = connection.execute(
            """SELECT provider, board_key, exact_name, evidence
               FROM author_identity_cap_aliases
               WHERE author_identity_id = ? ORDER BY ordinal""",
            (int(row["id"]),),
        ).fetchall()
        return AuthorIdentity(
            int(row["id"]),
            str(row["project_id"]),
            str(row["label"]),
            cast(ConfiguredBy, str(row["configured_by"])),
            str(row["evidence"]),
            tuple(str(item["exact_value"]) for item in aliases),
            str(row["config_fingerprint"]),
            str(row["created_at"]),
            cap_aliases=tuple(
                AuthorCapAlias(
                    str(item["provider"]),
                    str(item["board_key"]),
                    str(item["exact_name"]),
                    str(item["evidence"]),
                )
                for item in cap_aliases
            ),
        )

    def _run_from_row(self, row: sqlite3.Row, connection: sqlite3.Connection) -> ClassificationRun:
        articles = connection.execute(
            "SELECT article_parse_id, match_run_id, match_run_fingerprint, "
            "active_decisions_fingerprint FROM classification_run_articles "
            "WHERE classification_run_id = ? ORDER BY article_parse_id",
            (int(row["id"]),),
        ).fetchall()
        return ClassificationRun(
            int(row["id"]),
            str(row["project_id"]),
            int(row["author_identity_id"]),
            str(row["input_fingerprint"]),
            str(row["rules_version"]),
            cast(ArticleCoverage, str(row["article_coverage"])),
            _json_int_tuple(str(row["original_thread_parse_ids_json"]), "thread parse IDs"),
            _json_int_tuple(str(row["article_parse_ids_json"]), "article parse IDs"),
            _json_int_tuple(str(row["selected_match_run_ids_json"]), "match run IDs"),
            str(row["active_decisions_fingerprint"]),
            cast(RunStatus, str(row["status"])),
            _json_object(str(row["summary_json"]), "classification summary"),
            tuple(
                RunArticleReference(
                    int(item["article_parse_id"]),
                    int(item["match_run_id"]),
                    str(item["match_run_fingerprint"]),
                    str(item["active_decisions_fingerprint"]),
                )
                for item in articles
            ),
            str(row["created_at"]),
        )

    def _summary_from_row(self, row: sqlite3.Row) -> ClassificationRunSummary:
        return ClassificationRunSummary(
            int(row["id"]),
            str(row["project_id"]),
            int(row["author_identity_id"]),
            str(row["input_fingerprint"]),
            str(row["rules_version"]),
            cast(ArticleCoverage, str(row["article_coverage"])),
            len(_json_int_tuple(str(row["original_thread_parse_ids_json"]), "thread parse IDs")),
            len(_json_int_tuple(str(row["article_parse_ids_json"]), "article parse IDs")),
            len(_json_int_tuple(str(row["selected_match_run_ids_json"]), "match run IDs")),
            cast(RunStatus, str(row["status"])),
            _json_object(str(row["summary_json"]), "classification summary"),
            str(row["created_at"]),
        )

    def _post_from_row(self, row: sqlite3.Row) -> ClassificationPost:
        return ClassificationPost(
            int(row["id"]),
            int(row["classification_run_id"]),
            str(row["subject_key"]),
            _optional_int(row["post_id"]),
            int(row["selected_observation_id"]),
            int(row["source_parse_id"]),
            int(row["source_ordinal"]),
            _optional_string(row["provider"]),
            _optional_string(row["board_key"]),
            _optional_string(row["thread_key"]),
            _optional_int(row["original_number"]),
            cast(ActorStatus, str(row["actor_status"])),
            cast(ClassificationOrigin, str(row["actor_origin"])),
            str(row["actor_reason"]),
            cast(ListingStatus, str(row["listing_status"])),
            cast(ClassificationOrigin, str(row["listing_origin"])),
            str(row["listing_reason"]),
            cast(WorkBelonging, str(row["work_belonging"])),
            cast(ClassificationOrigin, str(row["work_origin"])),
            str(row["work_reason"]),
            cast(PostKind, str(row["post_kind"])),
            cast(ClassificationOrigin, str(row["post_kind_origin"])),
            str(row["kind_reason"]),
            cast(Acceptance, str(row["acceptance"])),
            cast(ClassificationOrigin, str(row["acceptance_origin"])),
            str(row["acceptance_reason"]),
            _optional_string(row["hold_reason"]),
            _json_object(str(row["evidence_json"]), "classification evidence"),
            int(row["listing_reference_count"]),
            int(row["confirmed_listing_count"]),
        )


def _candidate_evidence_is_valid(
    evidence: dict[str, object],
    selected: OriginalObservation | None,
    observations: dict[int, OriginalObservation],
    selected_thread_ids: set[int],
    run_parse_ids: set[int],
) -> bool:
    if selected is None:
        return not _int_list(evidence.get("observation_ids"))
    referenced = _int_list(evidence.get("observation_ids"))
    if not referenced or selected.id not in referenced or len(referenced) != len(set(referenced)):
        return False
    evidence_rows = evidence.get("observation_evidence")
    if not isinstance(evidence_rows, list):
        return False
    refs_by_id: dict[int, int] = {}
    for item in evidence_rows:
        if not isinstance(item, dict):
            return False
        observation_id = item.get("observation_id")
        parse_id = item.get("parse_id")
        if not isinstance(observation_id, int) or not isinstance(parse_id, int):
            return False
        if observation_id in refs_by_id:
            return False
        refs_by_id[observation_id] = parse_id
    if set(refs_by_id) != set(referenced):
        return False
    for observation_id in referenced:
        observation = observations.get(observation_id)
        if observation is None:
            return False
        if (
            observation.parse_id not in selected_thread_ids
            or observation.parse_id not in run_parse_ids
            or refs_by_id[observation_id] != observation.parse_id
        ):
            return False
        if selected.post_id is not None:
            if observation.post_id != selected.post_id:
                return False
        elif observation.thread_id != selected.thread_id or observation.number != selected.number:
            return False
    return True


def _int_list(value: object) -> list[int]:
    if not isinstance(value, list) or any(not isinstance(item, int) for item in value):
        return []
    return list(value)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_object(value: str, description: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"{description} is malformed") from error
    if not isinstance(parsed, dict):
        raise WorkspaceError(f"{description} is malformed")
    return cast(dict[str, object], parsed)


def _json_int_tuple(value: str, description: str) -> tuple[int, ...]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"{description} are malformed") from error
    if not isinstance(parsed, list) or any(not isinstance(item, int) for item in parsed):
        raise WorkspaceError(f"{description} are malformed")
    return tuple(parsed)


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _id_batches(values: tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
    return tuple(
        values[start : start + _SQLITE_SAFE_ID_BATCH_SIZE]
        for start in range(0, len(values), _SQLITE_SAFE_ID_BATCH_SIZE)
    )


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)
