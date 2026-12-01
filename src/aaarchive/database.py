"""SQLite v1 schemaと処理単位の接続管理。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from aaarchive.errors import UnsupportedSchemaError

SCHEMA_VERSION: Final = 1
BUSY_TIMEOUT_MS: Final = 5_000

_SCHEMA_STATEMENTS: Final[tuple[str, ...]] = (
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
_REQUIRED_COLUMNS: Final[dict[str, frozenset[str]]] = {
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
    """空のversion 0 databaseをv1と作品1件で初期化する。"""
    try:
        connection.execute("BEGIN IMMEDIATE")
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
            (project_id, name, created_at),
        )
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise


def ensure_supported_schema(connection: sqlite3.Connection) -> None:
    """未知schemaを初期化・読み替えずに拒否する。"""
    version_row = connection.execute("PRAGMA user_version").fetchone()
    version = int(version_row[0]) if version_row is not None else 0
    if version != SCHEMA_VERSION:
        raise UnsupportedSchemaError(
            f"unsupported workspace schema version {version}; expected {SCHEMA_VERSION}"
        )
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    required = {"projects", "source_seeds", "raw_artifacts", "fetch_records"}
    if not required.issubset(tables):
        missing = ", ".join(sorted(required - tables))
        raise UnsupportedSchemaError(f"workspace schema v1 is incomplete: missing {missing}")
    for table, required_columns in _REQUIRED_COLUMNS.items():
        columns = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
        if not required_columns.issubset(columns):
            missing = ", ".join(sorted(required_columns - columns))
            raise UnsupportedSchemaError(
                f"workspace schema v1 is incomplete: {table} is missing {missing}"
            )
