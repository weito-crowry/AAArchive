"""SQLite v3 schema、明示migration、処理単位の接続管理。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from aaarchive.errors import UnsupportedSchemaError

SCHEMA_VERSION: Final = 3
BUSY_TIMEOUT_MS: Final = 5_000

_SCHEMA_V1_STATEMENTS: Final[tuple[str, ...]] = (
    """CREATE TABLE projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL CHECK (length(trim(name)) > 0),
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE source_seeds (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (
            kind IN ('aggregator_index', 'aggregator_article', 'board_index', 'thread', 'unknown')
        ),
        created_at TEXT NOT NULL,
        UNIQUE (project_id, url)
    )""",
    """CREATE TABLE raw_artifacts (
        sha256 TEXT PRIMARY KEY CHECK (
            length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'
        ),
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        relative_path TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE fetch_records (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        source_kind TEXT NOT NULL CHECK (source_kind IN ('http', 'local_file')),
        requested_url TEXT,
        final_url TEXT,
        import_name TEXT,
        started_at TEXT NOT NULL,
        finished_at TEXT NOT NULL,
        http_status INTEGER,
        content_type TEXT,
        charset_hint TEXT,
        artifact_sha256 TEXT REFERENCES raw_artifacts(sha256),
        status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
        error_kind TEXT,
        error_message TEXT,
        CHECK (
            (status = 'succeeded' AND artifact_sha256 IS NOT NULL AND error_kind IS NULL)
            OR (status = 'failed' AND artifact_sha256 IS NULL AND error_kind IS NOT NULL)
        )
    )""",
    "CREATE INDEX idx_fetch_project_started ON fetch_records(project_id, started_at)",
    "CREATE INDEX idx_fetch_requested_url ON fetch_records(source_kind, requested_url, id)",
)

_V2_TABLE_STATEMENTS: Final[tuple[str, ...]] = (
    """CREATE TABLE parse_records (
        id INTEGER PRIMARY KEY,
        fetch_id INTEGER NOT NULL REFERENCES fetch_records(id),
        artifact_sha256 TEXT NOT NULL REFERENCES raw_artifacts(sha256),
        requested_url TEXT,
        final_url TEXT,
        adapter_id TEXT NOT NULL,
        adapter_revision TEXT NOT NULL,
        page_kind TEXT NOT NULL CHECK (
            page_kind IN (
                'board_index', 'thread', 'aggregator_index', 'aggregator_article', 'unknown'
            )
        ),
        title TEXT,
        encoding TEXT NOT NULL,
        encoding_source TEXT NOT NULL,
        input_fingerprint TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('succeeded', 'partial', 'failed', 'unsupported')),
        record_count INTEGER NOT NULL DEFAULT 0 CHECK (record_count >= 0),
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE parse_diagnostics (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        code TEXT NOT NULL,
        severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
        reference TEXT,
        message TEXT NOT NULL,
        UNIQUE (parse_id, ordinal)
    )""",
    """CREATE TABLE boards (
        id INTEGER PRIMARY KEY,
        provider TEXT NOT NULL,
        board_key TEXT NOT NULL,
        canonical_url TEXT NOT NULL,
        UNIQUE (provider, board_key)
    )""",
    """CREATE TABLE threads (
        id INTEGER PRIMARY KEY,
        board_id INTEGER NOT NULL REFERENCES boards(id),
        thread_key TEXT NOT NULL,
        title TEXT,
        canonical_url TEXT NOT NULL,
        UNIQUE (board_id, thread_key)
    )""",
    """CREATE TABLE thread_observations (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        thread_id INTEGER REFERENCES threads(id),
        title TEXT,
        observed_url TEXT,
        thread_key_raw TEXT,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE board_index_entries (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        thread_id INTEGER REFERENCES threads(id),
        url TEXT NOT NULL,
        title TEXT,
        display_text TEXT NOT NULL,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        UNIQUE (parse_id, ordinal)
    )""",
    """CREATE TABLE posts (
        id INTEGER PRIMARY KEY,
        thread_id INTEGER NOT NULL REFERENCES threads(id),
        original_number INTEGER NOT NULL,
        UNIQUE (thread_id, original_number)
    )""",
    """CREATE TABLE post_observations (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        post_id INTEGER REFERENCES posts(id),
        ordinal INTEGER NOT NULL,
        original_number INTEGER,
        number_raw TEXT,
        header_raw TEXT NOT NULL,
        name_raw TEXT,
        trip TEXT,
        email TEXT,
        datetime_raw TEXT,
        datetime_iso TEXT,
        uid TEXT,
        body TEXT NOT NULL,
        locator TEXT,
        deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0, 1)),
        UNIQUE (parse_id, ordinal)
    )""",
    """CREATE TABLE post_references (
        id INTEGER PRIMARY KEY,
        post_observation_id INTEGER NOT NULL REFERENCES post_observations(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('quote', 'link')),
        reference_text TEXT NOT NULL,
        url TEXT,
        target_board_key TEXT,
        target_thread_key TEXT,
        target_number INTEGER,
        UNIQUE (post_observation_id, ordinal)
    )""",
    """CREATE TABLE aggregate_articles (
        id INTEGER PRIMARY KEY,
        site_key TEXT NOT NULL,
        article_key TEXT NOT NULL,
        canonical_url TEXT NOT NULL,
        UNIQUE (site_key, article_key)
    )""",
    """CREATE TABLE article_observations (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        article_id INTEGER REFERENCES aggregate_articles(id),
        title TEXT,
        published_at_raw TEXT,
        original_thread_url TEXT,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE aggregate_index_entries (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL,
        article_url TEXT NOT NULL,
        title TEXT,
        display_text TEXT NOT NULL,
        episode_hint TEXT,
        published_at_raw TEXT,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        UNIQUE (parse_id, ordinal)
    )""",
    """CREATE TABLE listed_posts (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        article_id INTEGER REFERENCES aggregate_articles(id),
        ordinal INTEGER NOT NULL,
        original_number INTEGER,
        number_raw TEXT,
        header_raw TEXT NOT NULL,
        name_raw TEXT,
        trip TEXT,
        email TEXT,
        datetime_raw TEXT,
        datetime_iso TEXT,
        uid TEXT,
        body TEXT NOT NULL,
        locator TEXT,
        UNIQUE (parse_id, ordinal)
    )""",
    """CREATE TABLE source_link_candidates (
        id INTEGER PRIMARY KEY,
        parse_id INTEGER NOT NULL REFERENCES parse_records(id) ON DELETE CASCADE,
        owner_kind TEXT NOT NULL,
        owner_ordinal INTEGER NOT NULL,
        ordinal INTEGER NOT NULL,
        url TEXT,
        purpose TEXT NOT NULL,
        display_text TEXT NOT NULL,
        target_board_key TEXT,
        target_thread_key TEXT,
        target_number INTEGER,
        UNIQUE (parse_id, owner_kind, owner_ordinal, ordinal)
    )""",
)

_V3_TABLE_STATEMENTS: Final[tuple[str, ...]] = (
    """ALTER TABLE post_observations ADD COLUMN body_state TEXT NOT NULL DEFAULT 'unknown'
       CHECK (body_state IN ('present', 'empty', 'missing', 'deleted', 'unknown'))""",
    """ALTER TABLE listed_posts ADD COLUMN body_state TEXT NOT NULL DEFAULT 'unknown'
       CHECK (body_state IN ('present', 'empty', 'missing', 'deleted', 'unknown'))""",
    """UPDATE post_observations
       SET body_state = CASE
           WHEN EXISTS (
               SELECT 1 FROM parse_diagnostics AS d
               WHERE d.parse_id = post_observations.parse_id
                 AND d.code = 'post_body_missing'
                 AND d.reference = 'dt:' || post_observations.ordinal
           ) THEN 'missing'
           WHEN deleted = 1 THEN 'deleted'
           WHEN body = '' THEN 'empty'
           ELSE 'present'
       END""",
    """UPDATE listed_posts
       SET body_state = CASE
           WHEN EXISTS (
               SELECT 1 FROM parse_diagnostics AS d
               WHERE d.parse_id = listed_posts.parse_id
                 AND d.code = 'listed_post_body_missing'
                 AND d.reference = 'dt:' || listed_posts.ordinal
           ) THEN 'missing'
           WHEN body = '' THEN 'empty'
           ELSE 'present'
       END""",
    """CREATE TABLE discovery_candidates (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        provider TEXT,
        board_key TEXT,
        thread_key TEXT,
        status TEXT NOT NULL CHECK (
            status IN (
                'candidate', 'acquired', 'parsed', 'adopted', 'rejected', 'hold',
                'acquire_failed'
            )
        ),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, url)
    )""",
    """CREATE TABLE candidate_evidence (
        id INTEGER PRIMARY KEY,
        candidate_id INTEGER NOT NULL REFERENCES discovery_candidates(id) ON DELETE CASCADE,
        source_parse_id INTEGER REFERENCES parse_records(id),
        listed_post_id INTEGER REFERENCES listed_posts(id),
        post_observation_id INTEGER REFERENCES post_observations(id),
        reference_url TEXT,
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        created_by TEXT NOT NULL CHECK (created_by IN ('agent', 'human', 'system')),
        created_at TEXT NOT NULL,
        CHECK (
            source_parse_id IS NOT NULL OR listed_post_id IS NOT NULL
            OR post_observation_id IS NOT NULL OR reference_url IS NOT NULL
        )
    )""",
    """CREATE TABLE match_runs (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        article_parse_id INTEGER NOT NULL REFERENCES parse_records(id),
        candidate_parse_ids_json TEXT NOT NULL,
        rules_revision TEXT NOT NULL,
        input_fingerprint TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('succeeded', 'partial', 'failed')),
        summary_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (project_id, input_fingerprint)
    )""",
    """CREATE TABLE match_candidates (
        id INTEGER PRIMARY KEY,
        match_run_id INTEGER NOT NULL REFERENCES match_runs(id) ON DELETE CASCADE,
        listed_post_id INTEGER NOT NULL REFERENCES listed_posts(id),
        post_observation_id INTEGER REFERENCES post_observations(id),
        mechanical_status TEXT NOT NULL CHECK (
            mechanical_status IN ('matched', 'ambiguous', 'unmatched', 'conflict')
        ),
        evidence_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (match_run_id, listed_post_id, post_observation_id)
    )""",
    """CREATE TABLE match_decisions (
        id INTEGER PRIMARY KEY,
        match_candidate_id INTEGER NOT NULL REFERENCES match_candidates(id),
        decision TEXT NOT NULL CHECK (decision IN ('adopt', 'reject', 'hold')),
        actor TEXT NOT NULL CHECK (actor IN ('agent', 'human')),
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        revision INTEGER NOT NULL CHECK (revision > 0),
        created_at TEXT NOT NULL,
        UNIQUE (match_candidate_id, revision)
    )""",
)

_V1_REQUIRED_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "projects": frozenset({"id", "name", "created_at"}),
    "source_seeds": frozenset({"id", "project_id", "url", "kind", "created_at"}),
    "raw_artifacts": frozenset({"sha256", "size_bytes", "relative_path", "created_at"}),
    "fetch_records": frozenset(
        {
            "id",
            "project_id",
            "source_kind",
            "requested_url",
            "final_url",
            "import_name",
            "started_at",
            "finished_at",
            "http_status",
            "content_type",
            "charset_hint",
            "artifact_sha256",
            "status",
            "error_kind",
            "error_message",
        }
    ),
}

_V2_REQUIRED_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "parse_records": frozenset(
        {
            "id",
            "fetch_id",
            "artifact_sha256",
            "adapter_id",
            "adapter_revision",
            "page_kind",
            "title",
            "encoding",
            "encoding_source",
            "input_fingerprint",
            "status",
            "record_count",
            "created_at",
        }
    ),
    "parse_diagnostics": frozenset(
        {"id", "parse_id", "ordinal", "code", "severity", "reference", "message"}
    ),
    "boards": frozenset({"id", "provider", "board_key", "canonical_url"}),
    "threads": frozenset({"id", "board_id", "thread_key", "title", "canonical_url"}),
    "thread_observations": frozenset(
        {"id", "parse_id", "thread_id", "title", "observed_url", "thread_key_raw"}
    ),
    "board_index_entries": frozenset(
        {"id", "parse_id", "ordinal", "thread_id", "url", "title", "display_text"}
    ),
    "posts": frozenset({"id", "thread_id", "original_number"}),
    "post_observations": frozenset(
        {
            "id",
            "parse_id",
            "post_id",
            "ordinal",
            "original_number",
            "number_raw",
            "header_raw",
            "name_raw",
            "trip",
            "email",
            "datetime_raw",
            "datetime_iso",
            "uid",
            "body",
            "locator",
        }
    ),
    "post_references": frozenset(
        {
            "id",
            "post_observation_id",
            "ordinal",
            "kind",
            "reference_text",
            "url",
            "target_board_key",
            "target_thread_key",
            "target_number",
        }
    ),
    "aggregate_articles": frozenset({"id", "site_key", "article_key", "canonical_url"}),
    "article_observations": frozenset(
        {"id", "parse_id", "article_id", "title", "published_at_raw", "original_thread_url"}
    ),
    "aggregate_index_entries": frozenset(
        {
            "id",
            "parse_id",
            "ordinal",
            "article_url",
            "title",
            "display_text",
            "episode_hint",
            "published_at_raw",
        }
    ),
    "listed_posts": frozenset(
        {
            "id",
            "parse_id",
            "article_id",
            "ordinal",
            "original_number",
            "number_raw",
            "header_raw",
            "name_raw",
            "trip",
            "email",
            "datetime_raw",
            "datetime_iso",
            "uid",
            "body",
            "locator",
        }
    ),
    "source_link_candidates": frozenset(
        {
            "id",
            "parse_id",
            "owner_kind",
            "owner_ordinal",
            "ordinal",
            "url",
            "purpose",
            "display_text",
            "target_board_key",
            "target_thread_key",
            "target_number",
        }
    ),
}

_V1_TABLE_NAMES: Final[frozenset[str]] = frozenset(_V1_REQUIRED_COLUMNS)
_V2_TABLE_NAMES: Final[frozenset[str]] = frozenset(_V2_REQUIRED_COLUMNS)
_V3_REQUIRED_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "discovery_candidates": frozenset(
        {
            "id",
            "project_id",
            "url",
            "provider",
            "board_key",
            "thread_key",
            "status",
            "created_at",
            "updated_at",
        }
    ),
    "candidate_evidence": frozenset(
        {
            "id",
            "candidate_id",
            "source_parse_id",
            "listed_post_id",
            "post_observation_id",
            "reference_url",
            "reason",
            "created_by",
            "created_at",
        }
    ),
    "match_runs": frozenset(
        {
            "id",
            "project_id",
            "article_parse_id",
            "candidate_parse_ids_json",
            "rules_revision",
            "input_fingerprint",
            "status",
            "summary_json",
            "created_at",
        }
    ),
    "match_candidates": frozenset(
        {
            "id",
            "match_run_id",
            "listed_post_id",
            "post_observation_id",
            "mechanical_status",
            "evidence_json",
            "created_at",
        }
    ),
    "match_decisions": frozenset(
        {
            "id",
            "match_candidate_id",
            "decision",
            "actor",
            "reason",
            "revision",
            "created_at",
        }
    ),
}
_V3_TABLE_NAMES: Final[frozenset[str]] = frozenset(_V3_REQUIRED_COLUMNS)


@contextmanager
def connect_database(path: Path) -> Iterator[sqlite3.Connection]:
    """接続を開き、foreign keyとbusy timeoutを設定して明示的に閉じる。"""
    connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1_000)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        yield connection
    finally:
        connection.close()


def create_schema(
    connection: sqlite3.Connection, project_id: str, name: str, created_at: str
) -> None:
    """空のversion 0 databaseをv3と作品1件で初期化する。"""
    try:
        connection.execute("BEGIN IMMEDIATE")
        for statement in _SCHEMA_V1_STATEMENTS:
            connection.execute(statement)
        _create_v2_tables(connection)
        _create_v3_tables(connection)
        connection.execute(
            "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
            (project_id, name, created_at),
        )
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise


def migrate_schema(connection: sqlite3.Connection) -> bool:
    """既知のv1/v2をv3へ一transactionで明示移行し、v3はそのまま返す。"""
    version_row = connection.execute("PRAGMA user_version").fetchone()
    version = int(version_row[0]) if version_row is not None else 0
    if version == SCHEMA_VERSION:
        ensure_supported_schema(connection)
        return False
    if version not in {1, 2}:
        raise UnsupportedSchemaError(
            f"unsupported workspace schema version {version}; expected 1, 2, or {SCHEMA_VERSION}"
        )
    try:
        connection.execute("BEGIN IMMEDIATE")
        if version == 1:
            _validate_schema(connection, _V1_TABLE_NAMES, _V1_REQUIRED_COLUMNS, "v1")
            _create_v2_tables(connection)
        else:
            _validate_schema(
                connection,
                _V1_TABLE_NAMES | _V2_TABLE_NAMES,
                _V1_REQUIRED_COLUMNS | _V2_REQUIRED_COLUMNS,
                "v2",
            )
        _create_v3_tables(connection)
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return True


def ensure_supported_schema(connection: sqlite3.Connection) -> None:
    """未知schemaを初期化・読み替えずに拒否する。"""
    version_row = connection.execute("PRAGMA user_version").fetchone()
    version = int(version_row[0]) if version_row is not None else 0
    if version != SCHEMA_VERSION:
        raise UnsupportedSchemaError(
            f"unsupported workspace schema version {version}; expected {SCHEMA_VERSION}"
        )
    _validate_schema(
        connection,
        _V1_TABLE_NAMES | _V2_TABLE_NAMES | _V3_TABLE_NAMES,
        _V1_REQUIRED_COLUMNS | _V2_REQUIRED_COLUMNS | _V3_REQUIRED_COLUMNS,
        "v3",
    )


def _create_v2_tables(connection: sqlite3.Connection) -> None:
    for statement in _V2_TABLE_STATEMENTS:
        connection.execute(statement)
    connection.execute("CREATE INDEX idx_parse_fetch ON parse_records(fetch_id, id)")
    connection.execute("CREATE INDEX idx_parse_fingerprint ON parse_records(input_fingerprint, id)")
    connection.execute(
        "CREATE INDEX idx_post_observations_parse ON post_observations(parse_id, ordinal)"
    )
    connection.execute("CREATE INDEX idx_listed_posts_article ON listed_posts(article_id, ordinal)")


def _create_v3_tables(connection: sqlite3.Connection) -> None:
    for statement in _V3_TABLE_STATEMENTS:
        connection.execute(statement)
    connection.execute(
        "CREATE INDEX idx_discovery_candidates_project "
        "ON discovery_candidates(project_id, status, id)"
    )
    connection.execute(
        "CREATE INDEX idx_candidate_evidence_candidate ON candidate_evidence(candidate_id, id)"
    )
    connection.execute("CREATE INDEX idx_match_runs_project ON match_runs(project_id, id DESC)")
    connection.execute(
        "CREATE INDEX idx_match_candidates_run "
        "ON match_candidates(match_run_id, listed_post_id, id)"
    )
    connection.execute(
        "CREATE INDEX idx_match_decisions_candidate "
        "ON match_decisions(match_candidate_id, revision DESC)"
    )


def _validate_schema(
    connection: sqlite3.Connection,
    required_tables: frozenset[str],
    required_columns: dict[str, frozenset[str]],
    label: str,
) -> None:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if not required_tables.issubset(tables):
        missing = ", ".join(sorted(required_tables - tables))
        raise UnsupportedSchemaError(f"workspace schema {label} is incomplete: missing {missing}")
    if label == "v1" and tables != required_tables:
        extra = ", ".join(sorted(tables - required_tables))
        raise UnsupportedSchemaError(f"workspace schema v1 contains unknown tables: {extra}")
    for table, expected_columns in required_columns.items():
        columns = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
        if not expected_columns.issubset(columns):
            missing = ", ".join(sorted(expected_columns - columns))
            raise UnsupportedSchemaError(
                f"workspace schema {label} is incomplete: {table} is missing {missing}"
            )
