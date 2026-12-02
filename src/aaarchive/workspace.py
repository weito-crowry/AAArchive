"""作品workspaceと取得記録のSQLite操作。"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from aaarchive.database import (
    connect_database,
    create_schema,
    ensure_supported_schema,
    migrate_schema,
)
from aaarchive.errors import (
    InputValidationError,
    UnsupportedSchemaError,
    WorkspaceConflictError,
    WorkspaceError,
)
from aaarchive.models import (
    FetchRecord,
    Project,
    RawArtifact,
    SourceSeed,
    WorkspaceStatus,
)

SEED_KINDS = frozenset(
    {"aggregator_index", "aggregator_article", "board_index", "thread", "unknown"}
)


def migrate_workspace(root: Path) -> bool:
    """既存workspaceの既知schemaを明示migrationし、変更したかを返す。"""
    workspace_root = root.expanduser().resolve()
    db_path = workspace_root / "archive.sqlite3"
    if not db_path.is_file():
        raise WorkspaceError("workspace database was not found")
    with connect_database(db_path) as connection:
        return migrate_schema(connection)


def timestamp(value: datetime | None = None) -> str:
    """UTCのoffset付きISO 8601日時を返す。"""
    current = value or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return current.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Workspace:
    root: Path
    project: Project

    @property
    def db_path(self) -> Path:
        return self.root / "archive.sqlite3"

    @classmethod
    def init(cls, root: Path, name: str, *, now: datetime | None = None) -> Workspace:
        """workspaceを作成し、同じ作品なら既存状態を再利用する。"""
        cleaned_name = name.strip()
        if not cleaned_name:
            raise InputValidationError("project name must not be empty")
        workspace_root = root.expanduser().resolve()
        if workspace_root.exists() and not workspace_root.is_dir():
            raise WorkspaceError("workspace path is not a directory")
        workspace_root.mkdir(parents=True, exist_ok=True)
        for directory in ("raw", "exports", "reports"):
            (workspace_root / directory).mkdir(exist_ok=True)
        db_path = workspace_root / "archive.sqlite3"
        project_id = str(uuid4())
        try:
            with connect_database(db_path) as connection:
                version_row = connection.execute("PRAGMA user_version").fetchone()
                version = int(version_row[0]) if version_row is not None else 0
                if version == 0:
                    objects = connection.execute(
                        "SELECT type, name FROM sqlite_master "
                        "WHERE type IN ('table', 'view', 'trigger', 'index') "
                        "AND name NOT LIKE 'sqlite_%'"
                    ).fetchall()
                    if objects:
                        raise UnsupportedSchemaError("database has unversioned schema objects")
                    create_schema(connection, project_id, cleaned_name, timestamp(now))
                else:
                    ensure_supported_schema(connection)
                row = connection.execute(
                    "SELECT id, name, created_at FROM projects ORDER BY rowid LIMIT 1"
                ).fetchone()
                if row is None:
                    raise UnsupportedSchemaError("workspace schema v3 has no project")
                project = _project_from_row(row)
                if project.name != cleaned_name:
                    raise WorkspaceConflictError("workspace already belongs to a different project")
                return cls(workspace_root, project)
        except sqlite3.DatabaseError as error:
            raise WorkspaceError("workspace database could not be initialized") from error

    @classmethod
    def open(cls, root: Path) -> Workspace:
        """既存のschema v3 workspaceを開く。"""
        workspace_root = root.expanduser().resolve()
        db_path = workspace_root / "archive.sqlite3"
        if not db_path.is_file():
            raise WorkspaceError("workspace database was not found")
        try:
            with connect_database(db_path) as connection:
                ensure_supported_schema(connection)
                rows = connection.execute(
                    "SELECT id, name, created_at FROM projects ORDER BY rowid"
                ).fetchall()
                if len(rows) != 1:
                    raise UnsupportedSchemaError("workspace must contain exactly one project")
                return cls(workspace_root, _project_from_row(rows[0]))
        except sqlite3.DatabaseError as error:
            raise WorkspaceError("workspace database could not be opened") from error

    def status(self) -> WorkspaceStatus:
        with connect_database(self.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                """SELECT
                    (SELECT COUNT(*) FROM source_seeds WHERE project_id = ?) AS source_count,
                    (SELECT COUNT(*) FROM fetch_records WHERE project_id = ?) AS fetch_count,
                    (SELECT COUNT(*) FROM fetch_records WHERE project_id = ?
                     AND status = 'succeeded') AS successful_fetches,
                    (SELECT COUNT(*) FROM fetch_records WHERE project_id = ? AND status = 'failed')
                        AS failed_fetches,
                    (SELECT COUNT(*) FROM raw_artifacts) AS artifact_count""",
                (self.project.id,) * 4,
            ).fetchone()
        if row is None:
            raise WorkspaceError("workspace status could not be read")
        return WorkspaceStatus(
            self.project,
            int(row["source_count"]),
            int(row["fetch_count"]),
            int(row["successful_fetches"]),
            int(row["failed_fetches"]),
            int(row["artifact_count"]),
        )

    def add_source(
        self, url: str, kind: str = "unknown", *, now: datetime | None = None
    ) -> SourceSeed:
        from aaarchive.urls import normalize_http_url

        if kind not in SEED_KINDS:
            raise InputValidationError(f"unsupported source kind: {kind}")
        normalized_url = normalize_http_url(url)
        created_at = timestamp(now)
        with connect_database(self.db_path) as connection:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO source_seeds "
                    "(project_id, url, kind, created_at) VALUES (?, ?, ?, ?)",
                    (self.project.id, normalized_url, kind, created_at),
                )
                row = connection.execute(
                    "SELECT id, project_id, url, kind, created_at FROM source_seeds "
                    "WHERE project_id = ? AND url = ?",
                    (self.project.id, normalized_url),
                ).fetchone()
        if row is None:
            raise WorkspaceError("source seed could not be registered")
        return SourceSeed(
            int(row["id"]),
            str(row["project_id"]),
            str(row["url"]),
            str(row["kind"]),
            str(row["created_at"]),
        )

    def list_sources(
        self, *, limit: int = 50, offset: int = 0
    ) -> tuple[int, tuple[SourceSeed, ...]]:
        if limit < 1 or limit > 200 or offset < 0:
            raise InputValidationError("source page must use limit 1-200 and non-negative offset")
        with connect_database(self.db_path) as connection:
            ensure_supported_schema(connection)
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM source_seeds WHERE project_id = ?",
                    (self.project.id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                "SELECT id, project_id, url, kind, created_at FROM source_seeds "
                "WHERE project_id = ? ORDER BY id LIMIT ? OFFSET ?",
                (self.project.id, limit, offset),
            ).fetchall()
        items = tuple(
            SourceSeed(
                int(row["id"]),
                str(row["project_id"]),
                str(row["url"]),
                str(row["kind"]),
                str(row["created_at"]),
            )
            for row in rows
        )
        return total, items

    def get_artifact(self, sha256: str) -> RawArtifact | None:
        with connect_database(self.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                "SELECT sha256, size_bytes, relative_path, created_at FROM raw_artifacts "
                "WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
        if row is None:
            return None
        return _artifact_from_row(row)

    def latest_success(
        self,
        source_kind: str,
        requested_url: str | None,
    ) -> FetchRecord | None:
        with connect_database(self.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                """SELECT f.*, r.size_bytes AS artifact_size_bytes,
                          r.relative_path AS artifact_relative_path
                   FROM fetch_records AS f
                   LEFT JOIN raw_artifacts AS r ON r.sha256 = f.artifact_sha256
                   WHERE f.project_id = ? AND f.source_kind = ? AND f.status = 'succeeded'
                     AND f.requested_url IS ?
                   ORDER BY f.id DESC LIMIT 1""",
                (self.project.id, source_kind, requested_url),
            ).fetchone()
        return None if row is None else _fetch_from_row(row)

    def get_fetch(self, fetch_id: int) -> FetchRecord | None:
        with connect_database(self.db_path) as connection:
            ensure_supported_schema(connection)
            row = connection.execute(
                """SELECT f.*, r.size_bytes AS artifact_size_bytes,
                          r.relative_path AS artifact_relative_path
                   FROM fetch_records AS f
                   LEFT JOIN raw_artifacts AS r ON r.sha256 = f.artifact_sha256
                   WHERE f.project_id = ? AND f.id = ?""",
                (self.project.id, fetch_id),
            ).fetchone()
        return None if row is None else _fetch_from_row(row)

    def record_fetch(
        self,
        *,
        source_kind: str,
        requested_url: str | None,
        final_url: str | None,
        import_name: str | None,
        started_at: str,
        finished_at: str,
        status: str,
        artifact: RawArtifact | None = None,
        http_status: int | None = None,
        content_type: str | None = None,
        charset_hint: str | None = None,
        error_kind: str | None = None,
        error_message: str | None = None,
    ) -> FetchRecord:
        if source_kind not in {"http", "local_file"}:
            raise InputValidationError(f"unsupported fetch source kind: {source_kind}")
        if status not in {"succeeded", "failed"}:
            raise InputValidationError(f"unsupported fetch status: {status}")
        if (status == "succeeded") != (artifact is not None):
            raise InputValidationError(
                "successful fetches require an artifact and failures forbid one"
            )
        if status == "failed" and not error_kind:
            raise InputValidationError("failed fetches require an error kind")

        with connect_database(self.db_path) as connection:
            ensure_supported_schema(connection)
            with connection:
                if artifact is not None:
                    existing = connection.execute(
                        "SELECT size_bytes, relative_path FROM raw_artifacts WHERE sha256 = ?",
                        (artifact.sha256,),
                    ).fetchone()
                    if existing is None:
                        connection.execute(
                            "INSERT INTO raw_artifacts "
                            "(sha256, size_bytes, relative_path, created_at) VALUES (?, ?, ?, ?)",
                            (
                                artifact.sha256,
                                artifact.size_bytes,
                                artifact.relative_path,
                                artifact.created_at,
                            ),
                        )
                    elif (
                        int(existing["size_bytes"]) != artifact.size_bytes
                        or str(existing["relative_path"]) != artifact.relative_path
                    ):
                        raise WorkspaceError("raw artifact metadata conflicts with the database")
                cursor = connection.execute(
                    """INSERT INTO fetch_records (
                        project_id, source_kind, requested_url, final_url, import_name,
                        started_at, finished_at, http_status, content_type, charset_hint,
                        artifact_sha256, status, error_kind, error_message
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        self.project.id,
                        source_kind,
                        requested_url,
                        final_url,
                        import_name,
                        started_at,
                        finished_at,
                        http_status,
                        content_type,
                        charset_hint,
                        None if artifact is None else artifact.sha256,
                        status,
                        error_kind,
                        None if error_message is None else error_message[:500],
                    ),
                )
                if cursor.lastrowid is None:
                    raise WorkspaceError("fetch record could not be inserted")
                fetch_id = cursor.lastrowid
        record = self.get_fetch(fetch_id)
        if record is None:
            raise WorkspaceError("fetch record could not be read back")
        return record


def _project_from_row(row: sqlite3.Row) -> Project:
    return Project(str(row["id"]), str(row["name"]), str(row["created_at"]))


def _artifact_from_row(row: sqlite3.Row) -> RawArtifact:
    return RawArtifact(
        str(row["sha256"]),
        int(row["size_bytes"]),
        str(row["relative_path"]),
        str(row["created_at"]),
    )


def _fetch_from_row(row: sqlite3.Row) -> FetchRecord:
    return FetchRecord(
        int(row["id"]),
        str(row["project_id"]),
        str(row["source_kind"]),
        _optional_string(row["requested_url"]),
        _optional_string(row["final_url"]),
        _optional_string(row["import_name"]),
        str(row["started_at"]),
        str(row["finished_at"]),
        _optional_int(row["http_status"]),
        _optional_string(row["content_type"]),
        _optional_string(row["charset_hint"]),
        _optional_string(row["artifact_sha256"]),
        _optional_int(row["artifact_size_bytes"]),
        _optional_string(row["artifact_relative_path"]),
        str(row["status"]),
        _optional_string(row["error_kind"]),
        _optional_string(row["error_message"]),
    )


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int):
        raise WorkspaceError("workspace database contains a non-integer value")
    return value
