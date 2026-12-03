"""ParseRecordと共通観測をSQLiteへ保存し、型付きで読み出す。"""

import sqlite3
from typing import Literal, cast

from aaarchive.database import connect_database, ensure_supported_schema
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.parsing.models import (
    AggregateIndexEntry,
    ArticleObservation,
    BoardIndexEntry,
    Diagnostic,
    DiagnosticSeverity,
    PageKind,
    ParsePage,
    ParseRecord,
    ParseStatus,
    PostBodyState,
    PostObservation,
    PostReference,
    SourceLinkCandidate,
    ThreadIdentity,
)
from aaarchive.workspace import Workspace, timestamp

_MAX_PAGE_SIZE = 200
LiteralReferenceKind = Literal["quote", "link"]


class ParseRepository:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def find_reusable(self, fingerprint: str) -> ParseRecord | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                """SELECT * FROM parse_records
                   WHERE input_fingerprint = ? AND status = 'succeeded'
                   ORDER BY id DESC LIMIT 1""",
                (fingerprint,),
            ).fetchone()
        return None if row is None else _parse_record(row)

    def save(
        self,
        *,
        fetch_id: int,
        artifact_sha256: str,
        requested_url: str | None,
        final_url: str | None,
        adapter_id: str,
        adapter_revision: str,
        page: ParsePage,
        encoding: str,
        encoding_source: str,
        input_fingerprint: str,
    ) -> ParseRecord:
        created_at = timestamp()
        record_count = len(page.posts) + len(page.board_entries) + len(page.index_entries)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                cursor = connection.execute(
                    """INSERT INTO parse_records (
                        fetch_id, artifact_sha256, requested_url, final_url, adapter_id,
                        adapter_revision, page_kind, title, encoding, encoding_source,
                        input_fingerprint, status, record_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        fetch_id,
                        artifact_sha256,
                        requested_url,
                        final_url,
                        adapter_id,
                        adapter_revision,
                        page.page_kind,
                        page.title,
                        encoding,
                        encoding_source,
                        input_fingerprint,
                        page.status,
                        record_count,
                        created_at,
                    ),
                )
                if cursor.lastrowid is None:
                    raise WorkspaceError("parse record could not be inserted")
                parse_id = int(cursor.lastrowid)
                thread_id = _save_thread_identity(connection, page.thread_identity, page.title)
                article_id = _save_article(connection, page.article)
                if page.page_kind == "thread":
                    connection.execute(
                        """INSERT INTO thread_observations (
                            parse_id, thread_id, title, observed_url, thread_key_raw
                        ) VALUES (?, ?, ?, ?, ?)""",
                        (
                            parse_id,
                            thread_id,
                            page.title,
                            final_url or requested_url,
                            None
                            if page.thread_identity is None
                            else page.thread_identity.thread_key,
                        ),
                    )
                    self._save_thread_posts(connection, parse_id, thread_id, page.posts)
                elif page.page_kind == "board_index":
                    self._save_board_entries(connection, parse_id, page.board_entries)
                elif page.page_kind == "aggregator_index":
                    self._save_index_entries(connection, parse_id, page.index_entries)
                elif page.page_kind == "aggregator_article":
                    if page.article is not None:
                        connection.execute(
                            """INSERT INTO article_observations (
                                parse_id, article_id, title, published_at_raw, original_thread_url
                            ) VALUES (?, ?, ?, ?, ?)""",
                            (
                                parse_id,
                                article_id,
                                page.article.title,
                                page.article.published_at_raw,
                                page.article.original_thread_url,
                            ),
                        )
                    self._save_listed_posts(connection, parse_id, article_id, page.posts)
                for diagnostic_ordinal, diagnostic in enumerate(page.diagnostics, start=1):
                    connection.execute(
                        """INSERT INTO parse_diagnostics (
                            parse_id, ordinal, code, severity, reference, message
                        ) VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            parse_id,
                            diagnostic_ordinal,
                            diagnostic.code,
                            diagnostic.severity,
                            diagnostic.reference,
                            diagnostic.message,
                        ),
                    )
                self._save_source_links(connection, parse_id, page.source_links)
            row = connection.execute(
                "SELECT * FROM parse_records WHERE id = ?", (parse_id,)
            ).fetchone()
        if row is None:
            raise WorkspaceError("parse record could not be read back")
        return _parse_record(row)

    def list_parses(
        self, *, fetch_id: int | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[ParseRecord, ...]:
        _validate_page(limit, offset)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            if fetch_id is None:
                rows = connection.execute(
                    "SELECT * FROM parse_records ORDER BY id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
            else:
                rows = connection.execute(
                    """SELECT * FROM parse_records WHERE fetch_id = ?
                       ORDER BY id DESC LIMIT ? OFFSET ?""",
                    (fetch_id, limit, offset),
                ).fetchall()
        return tuple(_parse_record(row) for row in rows)

    def count_parses(self, *, fetch_id: int | None = None) -> int:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            if fetch_id is None:
                row = connection.execute("SELECT COUNT(*) FROM parse_records").fetchone()
            else:
                row = connection.execute(
                    "SELECT COUNT(*) FROM parse_records WHERE fetch_id = ?", (fetch_id,)
                ).fetchone()
        return 0 if row is None else int(row[0])

    def get_parse(self, parse_id: int) -> ParseRecord | None:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                "SELECT * FROM parse_records WHERE id = ?", (parse_id,)
            ).fetchone()
        return None if row is None else _parse_record(row)

    def get_diagnostics(self, parse_id: int) -> tuple[Diagnostic, ...]:
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            rows = connection.execute(
                "SELECT * FROM parse_diagnostics WHERE parse_id = ? ORDER BY ordinal",
                (parse_id,),
            ).fetchall()
        return tuple(
            Diagnostic(
                str(row["code"]),
                cast(DiagnosticSeverity, str(row["severity"])),
                str(row["message"]),
                _optional_string(row["reference"]),
            )
            for row in rows
        )

    def get_page(
        self,
        parse_id: int,
        *,
        limit: int = 50,
        offset: int = 0,
        include_body: bool = False,
    ) -> ParsePage | None:
        _validate_page(limit, offset)
        record = self.get_parse(parse_id)
        if record is None:
            return None
        diagnostics = self.get_diagnostics(parse_id)
        with connect_database(self.workspace.db_path) as connection:
            ensure_supported_schema(connection)
            if record.page_kind == "thread":
                identity, title = self._read_thread(connection, parse_id)
                posts = self._read_thread_posts(connection, parse_id, limit, offset, include_body)
                links = self._read_source_links(connection, parse_id)
                return ParsePage(
                    "thread",
                    record.status,
                    title,
                    identity,
                    posts=posts,
                    source_links=links,
                    diagnostics=diagnostics,
                )
            if record.page_kind == "board_index":
                board_entries = self._read_board_entries(connection, parse_id, limit, offset)
                return ParsePage(
                    "board_index",
                    record.status,
                    record.title,
                    board_entries=board_entries,
                    diagnostics=diagnostics,
                )
            if record.page_kind == "aggregator_index":
                index_entries = self._read_index_entries(connection, parse_id, limit, offset)
                return ParsePage(
                    "aggregator_index",
                    record.status,
                    record.title,
                    index_entries=index_entries,
                    diagnostics=diagnostics,
                )
            if record.page_kind == "aggregator_article":
                article = self._read_article(connection, parse_id)
                posts = self._read_listed_posts(connection, parse_id, limit, offset, include_body)
                links = self._read_source_links(connection, parse_id)
                return ParsePage(
                    "aggregator_article",
                    record.status,
                    None if article is None else article.title,
                    posts=posts,
                    article=article,
                    source_links=links,
                    diagnostics=diagnostics,
                )
        return ParsePage(
            record.page_kind,
            record.status,
            diagnostics=diagnostics,
        )

    @staticmethod
    def _save_thread_posts(
        connection: sqlite3.Connection,
        parse_id: int,
        thread_id: int | None,
        posts: tuple[PostObservation, ...],
    ) -> None:
        for post in posts:
            post_id = _save_post_identity(connection, thread_id, post.original_number)
            cursor = connection.execute(
                """INSERT INTO post_observations (
                    parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator,
                    deleted, body_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*_post_values(parse_id, post_id, post), _body_state(post)),
            )
            if cursor.lastrowid is None:
                raise WorkspaceError("post observation could not be inserted")
            observation_id = int(cursor.lastrowid)
            for ordinal, reference in enumerate(post.references, start=1):
                connection.execute(
                    """INSERT INTO post_references (
                        post_observation_id, ordinal, kind, reference_text, url,
                        target_board_key, target_thread_key, target_number
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        observation_id,
                        ordinal,
                        reference.kind,
                        reference.text,
                        reference.url,
                        reference.target_board_key,
                        reference.target_thread_key,
                        reference.target_number,
                    ),
                )

    @staticmethod
    def _save_board_entries(
        connection: sqlite3.Connection, parse_id: int, entries: tuple[BoardIndexEntry, ...]
    ) -> None:
        for entry in entries:
            thread_id = _save_thread_identity(connection, entry.thread_identity, entry.title)
            connection.execute(
                """INSERT INTO board_index_entries (
                    parse_id, ordinal, thread_id, url, title, display_text
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (parse_id, entry.ordinal, thread_id, entry.url, entry.title, entry.display_text),
            )

    @staticmethod
    def _save_index_entries(
        connection: sqlite3.Connection,
        parse_id: int,
        entries: tuple[AggregateIndexEntry, ...],
    ) -> None:
        for entry in entries:
            connection.execute(
                """INSERT INTO aggregate_index_entries (
                    parse_id, ordinal, article_url, title, display_text,
                    episode_hint, published_at_raw
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    parse_id,
                    entry.ordinal,
                    entry.article_url,
                    entry.title,
                    entry.display_text,
                    entry.episode_hint,
                    entry.published_at_raw,
                ),
            )

    @classmethod
    def _save_listed_posts(
        cls,
        connection: sqlite3.Connection,
        parse_id: int,
        article_id: int | None,
        posts: tuple[PostObservation, ...],
    ) -> None:
        for post in posts:
            connection.execute(
                """INSERT INTO listed_posts (
                    parse_id, article_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator,
                    body_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (parse_id, article_id, *cls._listed_post_values(post)),
            )
            for ordinal, reference in enumerate(post.references, start=1):
                connection.execute(
                    """INSERT INTO source_link_candidates (
                        parse_id, owner_kind, owner_ordinal, ordinal, url, purpose,
                        display_text, target_board_key, target_thread_key, target_number
                    ) VALUES (?, 'listed_post', ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        parse_id,
                        post.ordinal,
                        ordinal,
                        reference.url,
                        reference.kind,
                        reference.text,
                        reference.target_board_key,
                        reference.target_thread_key,
                        reference.target_number,
                    ),
                )

    @staticmethod
    def _listed_post_values(post: PostObservation) -> tuple[object, ...]:
        return (
            post.ordinal,
            post.original_number,
            post.number_raw,
            post.header_raw,
            post.name,
            post.trip,
            post.email,
            post.datetime_raw,
            post.datetime_iso,
            post.uid,
            post.body,
            post.locator,
            _body_state(post),
        )

    @staticmethod
    def _save_source_links(
        connection: sqlite3.Connection,
        parse_id: int,
        links: tuple[SourceLinkCandidate, ...],
    ) -> None:
        for link in links:
            connection.execute(
                """INSERT INTO source_link_candidates (
                    parse_id, owner_kind, owner_ordinal, ordinal, url, purpose,
                    display_text, target_board_key, target_thread_key, target_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    parse_id,
                    link.owner_kind,
                    link.owner_ordinal,
                    link.ordinal,
                    link.url,
                    link.purpose,
                    link.display_text,
                    None,
                    None,
                    link.target_number,
                ),
            )

    @staticmethod
    def _read_thread(
        connection: sqlite3.Connection, parse_id: int
    ) -> tuple[ThreadIdentity | None, str | None]:
        row = connection.execute(
            """SELECT t.thread_key, t.canonical_url, o.title, b.provider, b.board_key
               FROM thread_observations AS o
               LEFT JOIN threads AS t ON t.id = o.thread_id
               LEFT JOIN boards AS b ON b.id = t.board_id
               WHERE o.parse_id = ? ORDER BY o.id LIMIT 1""",
            (parse_id,),
        ).fetchone()
        if row is None:
            return None, None
        identity = None
        if row["thread_key"] is not None:
            identity = ThreadIdentity(
                str(row["provider"]),
                str(row["board_key"]),
                str(row["thread_key"]),
                str(row["canonical_url"]),
            )
        return identity, _optional_string(row["title"])

    @staticmethod
    def _read_thread_posts(
        connection: sqlite3.Connection,
        parse_id: int,
        limit: int,
        offset: int,
        include_body: bool,
    ) -> tuple[PostObservation, ...]:
        rows = connection.execute(
            """SELECT * FROM post_observations WHERE parse_id = ?
               ORDER BY ordinal LIMIT ? OFFSET ?""",
            (parse_id, limit, offset),
        ).fetchall()
        result: list[PostObservation] = []
        for row in rows:
            refs = connection.execute(
                "SELECT * FROM post_references WHERE post_observation_id = ? ORDER BY ordinal",
                (row["id"],),
            ).fetchall()
            references = tuple(
                PostReference(
                    cast(LiteralReferenceKind, str(ref["kind"])),
                    str(ref["reference_text"]),
                    _optional_string(ref["url"]),
                    _optional_string(ref["target_board_key"]),
                    _optional_string(ref["target_thread_key"]),
                    _optional_int(ref["target_number"]),
                )
                for ref in refs
            )
            result.append(_post_from_row(row, references, include_body))
        return tuple(result)

    @staticmethod
    def _read_board_entries(
        connection: sqlite3.Connection, parse_id: int, limit: int, offset: int
    ) -> tuple[BoardIndexEntry, ...]:
        rows = connection.execute(
            """SELECT e.*, t.thread_key, t.canonical_url, b.provider, b.board_key
               FROM board_index_entries AS e
               JOIN threads AS t ON t.id = e.thread_id
               JOIN boards AS b ON b.id = t.board_id
               WHERE e.parse_id = ? ORDER BY e.ordinal LIMIT ? OFFSET ?""",
            (parse_id, limit, offset),
        ).fetchall()
        return tuple(
            BoardIndexEntry(
                int(row["ordinal"]),
                str(row["url"]),
                _optional_string(row["title"]),
                str(row["display_text"]),
                ThreadIdentity(
                    str(row["provider"]),
                    str(row["board_key"]),
                    str(row["thread_key"]),
                    str(row["canonical_url"]),
                ),
            )
            for row in rows
        )

    @staticmethod
    def _read_index_entries(
        connection: sqlite3.Connection, parse_id: int, limit: int, offset: int
    ) -> tuple[AggregateIndexEntry, ...]:
        rows = connection.execute(
            """SELECT * FROM aggregate_index_entries WHERE parse_id = ?
               ORDER BY ordinal LIMIT ? OFFSET ?""",
            (parse_id, limit, offset),
        ).fetchall()
        return tuple(
            AggregateIndexEntry(
                int(row["ordinal"]),
                str(row["article_url"]),
                _optional_string(row["title"]),
                str(row["display_text"]),
                _optional_string(row["episode_hint"]),
                _optional_string(row["published_at_raw"]),
            )
            for row in rows
        )

    @staticmethod
    def _read_article(connection: sqlite3.Connection, parse_id: int) -> ArticleObservation | None:
        row = connection.execute(
            """SELECT a.* FROM article_observations AS o
               JOIN aggregate_articles AS a ON a.id = o.article_id
               WHERE o.parse_id = ? ORDER BY o.id LIMIT 1""",
            (parse_id,),
        ).fetchone()
        if row is None:
            return None
        observed = connection.execute(
            """SELECT title, published_at_raw, original_thread_url
               FROM article_observations WHERE parse_id = ? ORDER BY id LIMIT 1""",
            (parse_id,),
        ).fetchone()
        if observed is None:
            return None
        return ArticleObservation(
            str(row["site_key"]),
            str(row["article_key"]),
            str(row["canonical_url"]),
            _optional_string(observed["title"]),
            _optional_string(observed["published_at_raw"]),
            _optional_string(observed["original_thread_url"]),
        )

    @staticmethod
    def _read_listed_posts(
        connection: sqlite3.Connection,
        parse_id: int,
        limit: int,
        offset: int,
        include_body: bool,
    ) -> tuple[PostObservation, ...]:
        rows = connection.execute(
            """SELECT * FROM listed_posts WHERE parse_id = ?
               ORDER BY ordinal LIMIT ? OFFSET ?""",
            (parse_id, limit, offset),
        ).fetchall()
        posts: list[PostObservation] = []
        for row in rows:
            refs = connection.execute(
                """SELECT * FROM source_link_candidates
                   WHERE parse_id = ? AND owner_kind = 'listed_post' AND owner_ordinal = ?
                   ORDER BY ordinal""",
                (parse_id, int(row["ordinal"])),
            ).fetchall()
            references = tuple(
                PostReference(
                    cast(LiteralReferenceKind, str(ref["purpose"])),
                    str(ref["display_text"]),
                    _optional_string(ref["url"]),
                    _optional_string(ref["target_board_key"]),
                    _optional_string(ref["target_thread_key"]),
                    _optional_int(ref["target_number"]),
                )
                for ref in refs
            )
            posts.append(_post_from_row(row, references, include_body))
        return tuple(posts)

    @staticmethod
    def _read_source_links(
        connection: sqlite3.Connection, parse_id: int
    ) -> tuple[SourceLinkCandidate, ...]:
        rows = connection.execute(
            """SELECT * FROM source_link_candidates WHERE parse_id = ?
               AND owner_kind != 'listed_post' AND url IS NOT NULL
               ORDER BY owner_ordinal, ordinal""",
            (parse_id,),
        ).fetchall()
        return tuple(
            SourceLinkCandidate(
                str(row["owner_kind"]),
                int(row["owner_ordinal"]),
                int(row["ordinal"]),
                str(row["url"]),
                str(row["purpose"]),
                str(row["display_text"]),
                _optional_int(row["target_number"]),
            )
            for row in rows
        )


def _save_thread_identity(
    connection: sqlite3.Connection,
    identity: ThreadIdentity | None,
    title: str | None,
) -> int | None:
    if identity is None:
        return None
    board_url = f"https://jbbs.shitaraba.net/{identity.board_key}/"
    connection.execute(
        """INSERT INTO boards (provider, board_key, canonical_url) VALUES (?, ?, ?)
           ON CONFLICT(provider, board_key) DO UPDATE SET canonical_url = excluded.canonical_url""",
        (identity.provider, identity.board_key, board_url),
    )
    board = connection.execute(
        "SELECT id FROM boards WHERE provider = ? AND board_key = ?",
        (identity.provider, identity.board_key),
    ).fetchone()
    if board is None:
        raise WorkspaceError("board identity could not be read")
    board_id = int(board["id"])
    connection.execute(
        """INSERT INTO threads (board_id, thread_key, title, canonical_url)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(board_id, thread_key) DO UPDATE SET
           title = COALESCE(threads.title, excluded.title)""",
        (board_id, identity.thread_key, title, identity.canonical_url),
    )
    thread = connection.execute(
        "SELECT id FROM threads WHERE board_id = ? AND thread_key = ?",
        (board_id, identity.thread_key),
    ).fetchone()
    if thread is None:
        raise WorkspaceError("thread identity could not be read")
    return int(thread["id"])


def _save_article(connection: sqlite3.Connection, article: ArticleObservation | None) -> int | None:
    if article is None:
        return None
    connection.execute(
        """INSERT INTO aggregate_articles (site_key, article_key, canonical_url)
           VALUES (?, ?, ?)
           ON CONFLICT(site_key, article_key) DO UPDATE SET
           canonical_url = excluded.canonical_url""",
        (article.site_key, article.article_key, article.canonical_url),
    )
    row = connection.execute(
        "SELECT id FROM aggregate_articles WHERE site_key = ? AND article_key = ?",
        (article.site_key, article.article_key),
    ).fetchone()
    if row is None:
        raise WorkspaceError("aggregate article identity could not be read")
    return int(row["id"])


def _save_post_identity(
    connection: sqlite3.Connection, thread_id: int | None, number: int | None
) -> int | None:
    if thread_id is None or number is None:
        return None
    connection.execute(
        "INSERT INTO posts (thread_id, original_number) VALUES (?, ?) "
        "ON CONFLICT(thread_id, original_number) DO NOTHING",
        (thread_id, number),
    )
    row = connection.execute(
        "SELECT id FROM posts WHERE thread_id = ? AND original_number = ?",
        (thread_id, number),
    ).fetchone()
    if row is None:
        raise WorkspaceError("post identity could not be read")
    return int(row["id"])


def _post_values(parse_id: int, post_id: int | None, post: PostObservation) -> tuple[object, ...]:
    return (
        parse_id,
        post_id,
        post.ordinal,
        post.original_number,
        post.number_raw,
        post.header_raw,
        post.name,
        post.trip,
        post.email,
        post.datetime_raw,
        post.datetime_iso,
        post.uid,
        post.body,
        post.locator,
        int(post.deleted),
    )


def _post_from_row(
    row: sqlite3.Row, references: tuple[PostReference, ...], include_body: bool
) -> PostObservation:
    body_state = (
        cast(PostBodyState, str(row["body_state"])) if "body_state" in row.keys() else "unknown"
    )
    return PostObservation(
        int(row["ordinal"]),
        _optional_int(row["original_number"]),
        _optional_string(row["number_raw"]),
        str(row["header_raw"]),
        _optional_string(row["name_raw"]),
        _optional_string(row["trip"]),
        _optional_string(row["email"]),
        _optional_string(row["datetime_raw"]),
        _optional_string(row["datetime_iso"]),
        _optional_string(row["uid"]),
        _optional_string(row["body"]) if include_body else None,
        _optional_string(row["locator"]),
        bool(row["deleted"]) if "deleted" in row.keys() else False,
        references,
        body_state == "missing",
        body_state,
    )


def _body_state(post: PostObservation) -> PostBodyState:
    if post.body_state not in (None, "unknown"):
        return post.body_state
    if post.deleted:
        return "deleted"
    if post.body_missing or post.body is None:
        return "missing"
    return "empty" if post.body == "" else "present"


def _parse_record(row: sqlite3.Row) -> ParseRecord:
    return ParseRecord(
        int(row["id"]),
        int(row["fetch_id"]),
        str(row["artifact_sha256"]),
        _optional_string(row["requested_url"]),
        _optional_string(row["final_url"]),
        str(row["adapter_id"]),
        str(row["adapter_revision"]),
        cast(PageKind, str(row["page_kind"])),
        _optional_string(row["title"]),
        str(row["encoding"]),
        str(row["encoding_source"]),
        str(row["input_fingerprint"]),
        cast(ParseStatus, str(row["status"])),
        int(row["record_count"]),
        str(row["created_at"]),
    )


def _validate_page(limit: int, offset: int) -> None:
    if limit < 1 or limit > _MAX_PAGE_SIZE:
        raise InputValidationError(f"page limit must be between 1 and {_MAX_PAGE_SIZE}")
    if offset < 0:
        raise InputValidationError("page offset must not be negative")


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    raise WorkspaceError("workspace database contains a non-integer value")
