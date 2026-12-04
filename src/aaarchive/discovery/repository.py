"""I2観測の検索とI3候補・照合履歴のSQLite adapter。"""

import json
import sqlite3
from dataclasses import replace
from typing import cast

from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.discovery.bulk_matching import ParseDateObservations
from aaarchive.discovery.identity import normalize_candidate_url
from aaarchive.discovery.models import (
    CandidateEvidenceRecord,
    DiscoveryCandidate,
    DiscoveryStatus,
    ListedPostInput,
    MatchCandidate,
    MatchCandidateInput,
    MatchContext,
    MatchDecision,
    MatchRun,
    OriginalPostInput,
    ParseFingerprint,
    PostSearchHit,
    SearchPage,
    ThreadSearchHit,
)
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.parsing.models import PostBodyState
from aaarchive.workspace import Workspace, timestamp

_MAX_PAGE_SIZE = 200


class DiscoveryRepository:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def search_threads(
        self,
        *,
        title_contains: str | None,
        board_key_contains: str | None,
        thread_key_contains: str | None,
        limit: int,
        offset: int,
    ) -> SearchPage[ThreadSearchHit]:
        where = [
            "(" + _THREAD_PARSE_EXISTS + " OR " + _BOARD_ENTRY_EXISTS + ")",
        ]
        params: list[object] = [self.workspace.project.id, self.workspace.project.id]
        for column, value in (
            ("t.title", title_contains),
            ("b.board_key", board_key_contains),
            ("t.thread_key", thread_key_contains),
        ):
            if value:
                where.append(f"instr(COALESCE({column}, ''), ?) > 0")
                params.append(value)
        predicate = " AND ".join(where)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM threads AS t JOIN boards AS b ON b.id = t.board_id "
                    f"WHERE {predicate}",
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""SELECT t.id, b.provider, b.board_key, t.thread_key, t.title,
                           t.canonical_url,
                           (SELECT COUNT(*) FROM posts AS p WHERE p.thread_id = t.id) AS post_count
                    FROM threads AS t JOIN boards AS b ON b.id = t.board_id
                    WHERE {predicate}
                    ORDER BY b.provider, b.board_key, t.thread_key
                    LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            ).fetchall()
            hits = tuple(
                ThreadSearchHit(
                    int(row["id"]),
                    str(row["provider"]),
                    str(row["board_key"]),
                    str(row["thread_key"]),
                    _optional_string(row["title"]),
                    str(row["canonical_url"]),
                    int(row["post_count"]),
                    self._thread_observation_refs(connection, int(row["id"])),
                )
                for row in rows
            )
        return SearchPage(total, limit, offset, hits)

    def search_posts(
        self,
        *,
        scope: str,
        parse_id: int | None,
        number: int | None,
        trip_contains: str | None,
        uid_contains: str | None,
        datetime_contains: str | None,
        body_contains: str | None,
        title_contains: str | None,
        board_key_contains: str | None,
        thread_key_contains: str | None,
        limit: int,
        offset: int,
        sample_chars: int,
    ) -> SearchPage[PostSearchHit]:
        where = ["1 = 1"]
        params: list[object] = [self.workspace.project.id, self.workspace.project.id]
        if scope != "all":
            where.append("scope = ?")
            params.append(scope)
        if parse_id is not None:
            where.append("parse_id = ?")
            params.append(parse_id)
        if number is not None:
            where.append("original_number = ?")
            params.append(number)
        for column, value in (
            ("trip", trip_contains),
            ("uid", uid_contains),
            ("datetime_raw", datetime_contains),
            ("body", body_contains),
            ("title", title_contains),
            ("board_key", board_key_contains),
            ("thread_key", thread_key_contains),
        ):
            if value:
                where.append(f"instr(COALESCE({column}, ''), ?) > 0")
                params.append(value)
        predicate = " AND ".join(where)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    f"WITH observations AS ({_POST_OBSERVATIONS_CTE}) "
                    f"SELECT COUNT(*) FROM observations WHERE {predicate}",
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""WITH observations AS ({_POST_OBSERVATIONS_CTE})
                    SELECT scope, observation_id, parse_id, reference, title, provider,
                           board_key, thread_key, original_number, number_raw, name_raw,
                           trip, uid, datetime_raw, body_state, substr(body, 1, ?) AS body_sample
                    FROM observations
                    WHERE {predicate}
                    ORDER BY parse_id DESC, ordinal
                    LIMIT ? OFFSET ?""",
                (*params[:2], sample_chars, *params[2:], limit, offset),
            ).fetchall()
        hits = tuple(
            PostSearchHit(
                str(row["scope"]),
                int(row["observation_id"]),
                int(row["parse_id"]),
                str(row["reference"]),
                _optional_string(row["title"]),
                _optional_string(row["provider"]),
                _optional_string(row["board_key"]),
                _optional_string(row["thread_key"]),
                _optional_int(row["original_number"]),
                _optional_string(row["number_raw"]),
                _optional_string(row["name_raw"]),
                _optional_string(row["trip"]),
                _optional_string(row["uid"]),
                _optional_string(row["datetime_raw"]),
                cast(PostBodyState, str(row["body_state"])),
                str(row["body_sample"]),
            )
            for row in rows
        )
        return SearchPage(total, limit, offset, hits)

    def add_candidate(
        self,
        *,
        url: str,
        provider: str | None,
        board_key: str | None,
        thread_key: str | None,
        reason: str,
        source_parse_id: int | None,
        listed_post_id: int | None,
        post_observation_id: int | None,
        reference_url: str | None,
        created_by: str,
    ) -> DiscoveryCandidate:
        self._validate_evidence_references(source_parse_id, listed_post_id, post_observation_id)
        if source_parse_id is None and listed_post_id is None and post_observation_id is None:
            if reference_url is None:
                raise InputValidationError("candidate evidence requires a parse or reference URL")
        now = timestamp()
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                connection.execute(
                    """INSERT INTO discovery_candidates (
                        project_id, url, provider, board_key, thread_key, status, created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'candidate', ?, ?)
                    ON CONFLICT(project_id, url) DO NOTHING""",
                    (
                        self.workspace.project.id,
                        url,
                        provider,
                        board_key,
                        thread_key,
                        now,
                        now,
                    ),
                )
                row = connection.execute(
                    "SELECT id FROM discovery_candidates WHERE project_id = ? AND url = ?",
                    (self.workspace.project.id, url),
                ).fetchone()
                if row is None:
                    raise WorkspaceError("discovery candidate could not be registered")
                candidate_id = int(row["id"])
                connection.execute(
                    """INSERT INTO candidate_evidence (
                        candidate_id, source_parse_id, listed_post_id, post_observation_id,
                        reference_url, reason, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        candidate_id,
                        source_parse_id,
                        listed_post_id,
                        post_observation_id,
                        reference_url,
                        reason,
                        created_by,
                        now,
                    ),
                )
        candidate = self.get_candidate(candidate_id)
        if candidate is None:
            raise WorkspaceError("discovery candidate could not be read back")
        return candidate

    def list_candidates(
        self, *, status: str | None, limit: int, offset: int
    ) -> SearchPage[DiscoveryCandidate]:
        predicate = "project_id = ?"
        params: list[object] = [self.workspace.project.id]
        if status is not None:
            predicate += " AND status = ?"
            params.append(status)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM discovery_candidates WHERE {predicate}", params
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"SELECT * FROM discovery_candidates WHERE {predicate} "
                "ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = tuple(self._candidate_from_row(connection, row) for row in rows)
        return SearchPage(total, limit, offset, items)

    def get_candidate(self, candidate_id: int) -> DiscoveryCandidate | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                "SELECT * FROM discovery_candidates WHERE project_id = ? AND id = ?",
                (self.workspace.project.id, candidate_id),
            ).fetchone()
            return None if row is None else self._candidate_from_row(connection, row)

    def update_candidate_status(self, url: str, status: str) -> None:
        canonical_url, _ = normalize_candidate_url(url)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                connection.execute(
                    "UPDATE discovery_candidates SET status = ?, updated_at = ? "
                    "WHERE project_id = ? AND url = ? "
                    "AND status NOT IN ('adopted', 'rejected', 'hold')",
                    (status, timestamp(), self.workspace.project.id, canonical_url),
                )

    def match_context(
        self, article_parse_id: int, candidate_parse_ids: tuple[int, ...]
    ) -> MatchContext:
        article = self._parse_fingerprint(article_parse_id)
        if article.page_kind != "aggregator_article":
            raise InputValidationError("match_article requires an aggregator_article parse")
        if article.status not in {"succeeded", "partial"}:
            raise InputValidationError(f"article parse status {article.status} cannot be matched")
        thread_parses = tuple(self._parse_fingerprint(parse_id) for parse_id in candidate_parse_ids)
        for parse in thread_parses:
            if parse.page_kind != "thread":
                raise InputValidationError(
                    f"candidate parse {parse.id} has unsupported page kind {parse.page_kind}"
                )
            if parse.status not in {"succeeded", "partial"}:
                raise InputValidationError(
                    f"candidate thread parse {parse.id} status {parse.status} cannot be matched"
                )
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            listed_rows = connection.execute(
                """SELECT id, ordinal, original_number, trip, uid, datetime_raw, body, body_state
                   FROM listed_posts WHERE parse_id = ? ORDER BY ordinal""",
                (article_parse_id,),
            ).fetchall()
            listed_posts = tuple(
                ListedPostInput(
                    int(row["id"]),
                    int(row["ordinal"]),
                    _optional_int(row["original_number"]),
                    _optional_string(row["trip"]),
                    _optional_string(row["uid"]),
                    _optional_string(row["datetime_raw"]),
                    str(row["body"]),
                    cast(PostBodyState, str(row["body_state"])),
                )
                for row in listed_rows
            )
            original_posts = self._load_original_posts(connection, candidate_parse_ids)
        return MatchContext(article, listed_posts, thread_parses, original_posts)

    def match_date_observations(
        self,
        article_parse_ids: tuple[int, ...],
        thread_parse_ids: tuple[int, ...],
    ) -> tuple[tuple[ParseDateObservations, ...], tuple[ParseDateObservations, ...]]:
        """本文を読まず、明示されたparseの日時原表記と状態だけを取得する。"""
        all_ids = tuple(dict.fromkeys((*article_parse_ids, *thread_parse_ids)))
        parse_by_id: dict[int, ParseFingerprint] = {}
        article_dates: dict[int, list[str | None]] = {
            parse_id: [] for parse_id in article_parse_ids
        }
        thread_dates: dict[int, list[str | None]] = {parse_id: [] for parse_id in thread_parse_ids}
        if all_ids:
            placeholders = ",".join("?" for _ in all_ids)
            with connect_database(self.workspace.db_path) as connection:
                ensure_supported_schema(connection)
                parse_rows = connection.execute(
                    f"""SELECT p.id, p.page_kind, p.status, p.input_fingerprint
                        FROM parse_records AS p
                        JOIN fetch_records AS f ON f.id = p.fetch_id
                        WHERE f.project_id = ? AND p.id IN ({placeholders})""",
                    (self.workspace.project.id, *all_ids),
                ).fetchall()
                parse_by_id = {
                    int(row["id"]): ParseFingerprint(
                        int(row["id"]),
                        str(row["page_kind"]),
                        str(row["status"]),
                        str(row["input_fingerprint"]),
                    )
                    for row in parse_rows
                }
                if article_parse_ids:
                    article_placeholders = ",".join("?" for _ in article_parse_ids)
                    rows = connection.execute(
                        f"""SELECT lp.parse_id, lp.datetime_raw
                            FROM listed_posts AS lp
                            JOIN parse_records AS p ON p.id = lp.parse_id
                            JOIN fetch_records AS f ON f.id = p.fetch_id
                            WHERE f.project_id = ? AND lp.parse_id IN ({article_placeholders})
                            ORDER BY lp.parse_id, lp.ordinal""",
                        (self.workspace.project.id, *article_parse_ids),
                    ).fetchall()
                    for row in rows:
                        article_dates[int(row["parse_id"])].append(
                            _optional_string(row["datetime_raw"])
                        )
                if thread_parse_ids:
                    thread_placeholders = ",".join("?" for _ in thread_parse_ids)
                    rows = connection.execute(
                        f"""SELECT po.parse_id, po.datetime_raw
                            FROM post_observations AS po
                            JOIN parse_records AS p ON p.id = po.parse_id
                            JOIN fetch_records AS f ON f.id = p.fetch_id
                            WHERE f.project_id = ? AND po.parse_id IN ({thread_placeholders})
                            ORDER BY po.parse_id, po.ordinal""",
                        (self.workspace.project.id, *thread_parse_ids),
                    ).fetchall()
                    for row in rows:
                        thread_dates[int(row["parse_id"])].append(
                            _optional_string(row["datetime_raw"])
                        )

        article_inputs = tuple(
            ParseDateObservations(
                parse_id, parse_by_id.get(parse_id), tuple(article_dates[parse_id])
            )
            for parse_id in article_parse_ids
        )
        thread_inputs = tuple(
            ParseDateObservations(
                parse_id, parse_by_id.get(parse_id), tuple(thread_dates[parse_id])
            )
            for parse_id in thread_parse_ids
        )
        return article_inputs, thread_inputs

    def save_match_run(
        self,
        *,
        article_parse_id: int,
        candidate_parse_ids: tuple[int, ...],
        rules_revision: str,
        input_fingerprint: str,
        status: str,
        summary: dict[str, object],
        candidates: tuple[MatchCandidateInput, ...],
    ) -> tuple[MatchRun, bool]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                existing = connection.execute(
                    "SELECT * FROM match_runs WHERE project_id = ? AND input_fingerprint = ?",
                    (self.workspace.project.id, input_fingerprint),
                ).fetchone()
                if existing is not None:
                    return replace(_match_run_from_row(existing), reused=True), True
                cursor = connection.execute(
                    """INSERT INTO match_runs (
                        project_id, article_parse_id, candidate_parse_ids_json, rules_revision,
                        input_fingerprint, status, summary_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        self.workspace.project.id,
                        article_parse_id,
                        json.dumps(candidate_parse_ids, separators=(",", ":")),
                        rules_revision,
                        input_fingerprint,
                        status,
                        json.dumps(
                            summary,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        timestamp(),
                    ),
                )
                if cursor.lastrowid is None:
                    raise WorkspaceError("match run could not be inserted")
                match_run_id = int(cursor.lastrowid)
                created_at = timestamp()
                for candidate in candidates:
                    connection.execute(
                        """INSERT INTO match_candidates (
                            match_run_id, listed_post_id, post_observation_id,
                            mechanical_status, evidence_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            match_run_id,
                            candidate.listed_post_id,
                            candidate.post_observation_id,
                            candidate.mechanical_status,
                            json.dumps(
                                candidate.evidence,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            ),
                            created_at,
                        ),
                    )
                row = connection.execute(
                    "SELECT * FROM match_runs WHERE id = ?", (match_run_id,)
                ).fetchone()
                if row is None:
                    raise WorkspaceError("match run could not be read back")
                return _match_run_from_row(row), False

    def get_match(self, match_run_id: int) -> MatchRun | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                "SELECT * FROM match_runs WHERE project_id = ? AND id = ?",
                (self.workspace.project.id, match_run_id),
            ).fetchone()
        return None if row is None else _match_run_from_row(row)

    def list_match_candidates(
        self,
        match_run_id: int,
        *,
        limit: int,
        offset: int,
        listed_post_id: int | None,
        mechanical_status: str | None,
    ) -> SearchPage[MatchCandidate]:
        where = ["r.project_id = ?", "r.id = ?"]
        params: list[object] = [self.workspace.project.id, match_run_id]
        if listed_post_id is not None:
            where.append("c.listed_post_id = ?")
            params.append(listed_post_id)
        if mechanical_status is not None:
            where.append("c.mechanical_status = ?")
            params.append(mechanical_status)
        predicate = " AND ".join(where)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM match_candidates AS c JOIN match_runs AS r "
                    f"ON r.id = c.match_run_id WHERE {predicate}",
                    params,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""SELECT c.* FROM match_candidates AS c JOIN match_runs AS r
                   ON r.id = c.match_run_id WHERE {predicate}
                   ORDER BY c.listed_post_id, c.id LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            ).fetchall()
            candidates = tuple(self._match_candidate_from_row(connection, row) for row in rows)
        return SearchPage(total, limit, offset, candidates)

    def decide_match(
        self, match_candidate_id: int, *, decision: str, actor: str, reason: str
    ) -> MatchDecision:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                candidate = connection.execute(
                    """SELECT c.post_observation_id FROM match_candidates AS c
                       JOIN match_runs AS r ON r.id = c.match_run_id
                       WHERE r.project_id = ? AND c.id = ?""",
                    (self.workspace.project.id, match_candidate_id),
                ).fetchone()
                if candidate is None:
                    raise InputValidationError("match candidate was not found")
                if candidate["post_observation_id"] is None and decision == "adopt":
                    raise InputValidationError("an unmatched outcome cannot be adopted")
                revision_row = connection.execute(
                    "SELECT COALESCE(MAX(revision), 0) + 1 FROM match_decisions "
                    "WHERE match_candidate_id = ?",
                    (match_candidate_id,),
                ).fetchone()
                revision = int(revision_row[0])
                now = timestamp()
                cursor = connection.execute(
                    """INSERT INTO match_decisions (
                        match_candidate_id, decision, actor, reason, revision, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (match_candidate_id, decision, actor, reason, revision, now),
                )
                if cursor.lastrowid is None:
                    raise WorkspaceError("match decision could not be inserted")
                return MatchDecision(
                    int(cursor.lastrowid),
                    match_candidate_id,
                    decision,
                    actor,
                    reason,
                    revision,
                    now,
                )

    def status(self) -> DiscoveryStatus:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            parse_counts = connection.execute(
                """SELECT
                    SUM(CASE WHEN p.page_kind = 'aggregator_article' THEN 1 ELSE 0 END)
                        AS article_count,
                    SUM(CASE WHEN p.page_kind = 'thread' THEN 1 ELSE 0 END) AS thread_count
                   FROM parse_records AS p JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE f.project_id = ?""",
                (self.workspace.project.id,),
            ).fetchone()
            candidate_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM discovery_candidates "
                "WHERE project_id = ? GROUP BY status",
                (self.workspace.project.id,),
            ).fetchall()
            candidate_counts = {str(row["status"]): int(row["count"]) for row in candidate_rows}
            candidate_count = sum(candidate_counts.values())
            run_row = connection.execute(
                "SELECT * FROM match_runs WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                (self.workspace.project.id,),
            ).fetchone()
            run_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM match_runs WHERE project_id = ?",
                    (self.workspace.project.id,),
                ).fetchone()[0]
            )
            undecided = 0
            latest_run_id: int | None = None
            latest_summary: dict[str, object] | None = None
            if run_row is not None:
                latest_run_id = int(run_row["id"])
                latest_summary = _json_object(str(run_row["summary_json"]))
                undecided = int(
                    connection.execute(
                        """SELECT COUNT(*) FROM match_candidates AS c
                           WHERE c.match_run_id = ? AND NOT EXISTS (
                               SELECT 1 FROM match_decisions AS d
                               WHERE d.match_candidate_id = c.id
                           )""",
                        (latest_run_id,),
                    ).fetchone()[0]
                )
            source_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM source_seeds WHERE project_id = ?",
                    (self.workspace.project.id,),
                ).fetchone()[0]
            )
        return DiscoveryStatus(
            source_count,
            _row_count(parse_counts["article_count"]),
            _row_count(parse_counts["thread_count"]),
            candidate_count,
            candidate_counts,
            run_count,
            latest_run_id,
            latest_summary,
            undecided,
        )

    def _parse_fingerprint(self, parse_id: int) -> ParseFingerprint:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                """SELECT p.id, p.page_kind, p.status, p.input_fingerprint
                   FROM parse_records AS p JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE f.project_id = ? AND p.id = ?""",
                (self.workspace.project.id, parse_id),
            ).fetchone()
        if row is None:
            raise InputValidationError(f"parse record {parse_id} was not found")
        return ParseFingerprint(
            int(row["id"]),
            str(row["page_kind"]),
            str(row["status"]),
            str(row["input_fingerprint"]),
        )

    def _load_original_posts(
        self, connection: sqlite3.Connection, candidate_parse_ids: tuple[int, ...]
    ) -> tuple[OriginalPostInput, ...]:
        if not candidate_parse_ids:
            return ()
        placeholders = ",".join("?" for _ in candidate_parse_ids)
        rows = connection.execute(
            f"""SELECT po.id, po.parse_id, po.post_id, thread_obs.thread_id, b.provider,
                       b.board_key, t.thread_key, po.ordinal, po.original_number, po.trip,
                       po.uid, po.datetime_raw, po.body, po.body_state
                FROM post_observations AS po
                JOIN parse_records AS p ON p.id = po.parse_id
                JOIN fetch_records AS f ON f.id = p.fetch_id
                LEFT JOIN thread_observations AS thread_obs ON thread_obs.parse_id = po.parse_id
                LEFT JOIN threads AS t ON t.id = thread_obs.thread_id
                LEFT JOIN boards AS b ON b.id = t.board_id
                WHERE f.project_id = ? AND po.parse_id IN ({placeholders})
                ORDER BY po.parse_id, po.ordinal""",
            (self.workspace.project.id, *candidate_parse_ids),
        ).fetchall()
        return tuple(
            OriginalPostInput(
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
                _optional_string(row["uid"]),
                _optional_string(row["datetime_raw"]),
                str(row["body"]),
                cast(PostBodyState, str(row["body_state"])),
            )
            for row in rows
        )

    def _validate_evidence_references(
        self,
        source_parse_id: int | None,
        listed_post_id: int | None,
        post_observation_id: int | None,
    ) -> None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            for parse_id in (source_parse_id,):
                if parse_id is not None and not self._parse_exists(connection, parse_id):
                    raise InputValidationError(f"source parse {parse_id} was not found")
            if (
                listed_post_id is not None
                and not connection.execute(
                    """SELECT 1 FROM listed_posts AS lp
                   JOIN parse_records AS p ON p.id = lp.parse_id
                   JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE f.project_id = ? AND lp.id = ?""",
                    (self.workspace.project.id, listed_post_id),
                ).fetchone()
            ):
                raise InputValidationError(f"listed post {listed_post_id} was not found")
            if (
                post_observation_id is not None
                and not connection.execute(
                    """SELECT 1 FROM post_observations AS po
                   JOIN parse_records AS p ON p.id = po.parse_id
                   JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE f.project_id = ? AND po.id = ?""",
                    (self.workspace.project.id, post_observation_id),
                ).fetchone()
            ):
                raise InputValidationError(f"post observation {post_observation_id} was not found")

    def _parse_exists(self, connection: sqlite3.Connection, parse_id: int) -> bool:
        return (
            connection.execute(
                """SELECT 1 FROM parse_records AS p
                   JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE f.project_id = ? AND p.id = ?""",
                (self.workspace.project.id, parse_id),
            ).fetchone()
            is not None
        )

    def _thread_observation_refs(
        self, connection: sqlite3.Connection, thread_id: int
    ) -> tuple[str, ...]:
        rows = connection.execute(
            """SELECT reference FROM (
                   SELECT 'thread_observation:' || o.id || '@parse:' || o.parse_id AS reference,
                          o.parse_id AS parse_id, o.id AS observation_id
                   FROM thread_observations AS o
                   JOIN parse_records AS p ON p.id = o.parse_id
                   JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE o.thread_id = ? AND f.project_id = ?
                   UNION ALL
                   SELECT 'board_index_entry:' || e.id || '@parse:' || e.parse_id AS reference,
                          e.parse_id AS parse_id, e.id AS observation_id
                   FROM board_index_entries AS e
                   JOIN parse_records AS p ON p.id = e.parse_id
                   JOIN fetch_records AS f ON f.id = p.fetch_id
                   WHERE e.thread_id = ? AND f.project_id = ?
               ) ORDER BY parse_id DESC, observation_id DESC LIMIT 10""",
            (
                thread_id,
                self.workspace.project.id,
                thread_id,
                self.workspace.project.id,
            ),
        ).fetchall()
        return tuple(str(row["reference"]) for row in rows)

    def _candidate_from_row(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> DiscoveryCandidate:
        candidate_id = int(row["id"])
        count = int(
            connection.execute(
                "SELECT COUNT(*) FROM candidate_evidence WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()[0]
        )
        evidence_rows = connection.execute(
            """SELECT * FROM candidate_evidence WHERE candidate_id = ?
               ORDER BY id DESC LIMIT 5""",
            (candidate_id,),
        ).fetchall()
        evidence = tuple(
            CandidateEvidenceRecord(
                int(item["id"]),
                _optional_int(item["source_parse_id"]),
                _optional_int(item["listed_post_id"]),
                _optional_int(item["post_observation_id"]),
                _optional_string(item["reference_url"]),
                str(item["reason"]),
                str(item["created_by"]),
                str(item["created_at"]),
            )
            for item in reversed(evidence_rows)
        )
        return DiscoveryCandidate(
            candidate_id,
            str(row["project_id"]),
            str(row["url"]),
            _optional_string(row["provider"]),
            _optional_string(row["board_key"]),
            _optional_string(row["thread_key"]),
            str(row["status"]),
            count,
            evidence,
            str(row["created_at"]),
            str(row["updated_at"]),
        )

    def _match_candidate_from_row(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> MatchCandidate:
        candidate_id = int(row["id"])
        decision_rows = connection.execute(
            "SELECT * FROM match_decisions WHERE match_candidate_id = ? ORDER BY revision",
            (candidate_id,),
        ).fetchall()
        decisions = tuple(
            MatchDecision(
                int(item["id"]),
                candidate_id,
                str(item["decision"]),
                str(item["actor"]),
                str(item["reason"]),
                int(item["revision"]),
                str(item["created_at"]),
            )
            for item in decision_rows
        )
        return MatchCandidate(
            candidate_id,
            int(row["match_run_id"]),
            int(row["listed_post_id"]),
            _optional_int(row["post_observation_id"]),
            str(row["mechanical_status"]),
            _json_object(str(row["evidence_json"])),
            decisions,
            str(row["created_at"]),
        )


_THREAD_PARSE_EXISTS = """EXISTS (
    SELECT 1 FROM thread_observations AS o
    JOIN parse_records AS p ON p.id = o.parse_id
    JOIN fetch_records AS f ON f.id = p.fetch_id
    WHERE o.thread_id = t.id AND f.project_id = ?
)"""
_BOARD_ENTRY_EXISTS = """EXISTS (
    SELECT 1 FROM board_index_entries AS e
    JOIN parse_records AS p ON p.id = e.parse_id
    JOIN fetch_records AS f ON f.id = p.fetch_id
    WHERE e.thread_id = t.id AND f.project_id = ?
)"""
_POST_OBSERVATIONS_CTE = """SELECT 'original' AS scope, po.id AS observation_id,
    po.parse_id, 'post_observation:' || po.id || '@parse:' || po.parse_id AS reference,
    COALESCE(thread_obs.title, t.title, p.title) AS title, b.provider, b.board_key, t.thread_key,
    po.original_number, po.number_raw, po.name_raw, po.trip, po.uid, po.datetime_raw,
    po.body_state, po.body, po.ordinal
    FROM post_observations AS po
    JOIN parse_records AS p ON p.id = po.parse_id
    JOIN fetch_records AS f ON f.id = p.fetch_id
    LEFT JOIN thread_observations AS thread_obs ON thread_obs.parse_id = po.parse_id
    LEFT JOIN threads AS t ON t.id = thread_obs.thread_id
    LEFT JOIN boards AS b ON b.id = t.board_id
    WHERE f.project_id = ?
UNION ALL
    SELECT 'listed' AS scope, lp.id AS observation_id, lp.parse_id,
    'listed_post:' || lp.id || '@parse:' || lp.parse_id AS reference,
    COALESCE(ao.title, p.title) AS title, NULL AS provider, NULL AS board_key,
    NULL AS thread_key, lp.original_number, lp.number_raw, lp.name_raw, lp.trip,
    lp.uid, lp.datetime_raw, lp.body_state, lp.body, lp.ordinal
    FROM listed_posts AS lp
    JOIN parse_records AS p ON p.id = lp.parse_id
    JOIN fetch_records AS f ON f.id = p.fetch_id
    LEFT JOIN article_observations AS ao ON ao.parse_id = lp.parse_id
    WHERE f.project_id = ?"""


def _match_run_from_row(row: sqlite3.Row) -> MatchRun:
    parse_ids = json.loads(str(row["candidate_parse_ids_json"]))
    return MatchRun(
        int(row["id"]),
        str(row["project_id"]),
        int(row["article_parse_id"]),
        tuple(int(value) for value in parse_ids),
        str(row["rules_revision"]),
        str(row["input_fingerprint"]),
        str(row["status"]),
        _json_object(str(row["summary_json"])),
        str(row["created_at"]),
    )


def _json_object(value: str) -> dict[str, object]:
    decoded = json.loads(value)
    return {str(key): item for key, item in decoded.items()} if isinstance(decoded, dict) else {}


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    raise WorkspaceError("workspace database contains a non-integer value")


def _row_count(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    raise WorkspaceError("workspace database contains a non-integer count")
