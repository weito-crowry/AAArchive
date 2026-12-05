import hashlib
import sqlite3
from pathlib import Path

import pytest

from aaarchive import database
from aaarchive.database import connect_database
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace, migrate_workspace

_RAW = b"<html><body>fictional-aa-fixture</body></html>"
_THREAD_BODY = "本文\n  AA whitespace  "
_LISTED_BODY = "まとめ掲載本文"


def _v2_workspace(root: Path) -> Path:
    root.mkdir(parents=True)
    artifact = RawStore(root).store(_RAW)
    database_path = root / "archive.sqlite3"
    with connect_database(database_path) as connection:
        for statement in database._SCHEMA_V1_STATEMENTS:
            connection.execute(statement)
        database._create_v2_tables(connection)
        connection.execute(
            "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
            ("fixture-project", "架空の移行fixture", "2026-12-02T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        for fetch_id, url in (
            (1, "https://board.example.test/thread/123"),
            (2, "https://aggregate.example.test/article/1"),
        ):
            connection.execute(
                """INSERT INTO fetch_records (
                    id, project_id, source_kind, requested_url, final_url, import_name,
                    started_at, finished_at, http_status, content_type, charset_hint,
                    artifact_sha256, status, error_kind, error_message
                ) VALUES (?, ?, 'http', ?, ?, NULL, ?, ?, 200, 'text/html', 'utf-8', ?,
                          'succeeded', NULL, NULL)""",
                (
                    fetch_id,
                    "fixture-project",
                    url,
                    url,
                    "2026-12-02T00:00:01+00:00",
                    "2026-12-02T00:00:02+00:00",
                    artifact.sha256,
                ),
            )
        connection.execute(
            """INSERT INTO parse_records VALUES (
                1, 1, ?, 'https://board.example.test/thread/123',
                'https://board.example.test/thread/123', 'shitaraba', '1', 'thread',
                '架空thread', 'utf-8', 'http_charset', 'thread-fingerprint',
                'partial', 1, '2026-12-02T00:00:03+00:00'
            )""",
            (artifact.sha256,),
        )
        connection.execute(
            """INSERT INTO parse_records VALUES (
                2, 2, ?, 'https://aggregate.example.test/article/1',
                'https://aggregate.example.test/article/1', 'fictional_aggregate', '1',
                'aggregator_article', '架空記事', 'utf-8', 'http_charset', 'article-fingerprint',
                'succeeded', 1, '2026-12-02T00:00:04+00:00'
            )""",
            (artifact.sha256,),
        )
        connection.execute(
            "INSERT INTO boards VALUES (1, 'fictional', 'board-a', 'https://board.example.test/')"
        )
        connection.execute(
            "INSERT INTO threads VALUES (1, 1, '123', '架空thread', 'https://board.example.test/thread/123')"
        )
        connection.execute(
            "INSERT INTO thread_observations VALUES (1, 1, 1, '架空thread', "
            "'https://board.example.test/thread/123', '123', '{}')"
        )
        connection.execute("INSERT INTO posts VALUES (1, 1, 7)")
        connection.execute(
            """INSERT INTO post_observations VALUES (
                1, 1, 1, 1, 7, '7', 'header', '作者', 'trip', NULL,
                '2026/12/02', '2026-12-02T00:00:00+00:00', 'uid', ?, 'a:7', 0
            )""",
            (_THREAD_BODY,),
        )
        connection.execute(
            "INSERT INTO aggregate_articles VALUES (1, 'fictional', '1', 'https://aggregate.example.test/article/1')"
        )
        connection.execute(
            "INSERT INTO article_observations VALUES (1, 2, 1, '架空記事', NULL, NULL, '{}')"
        )
        connection.execute(
            """INSERT INTO listed_posts VALUES (
                1, 2, 1, 1, 7, '7', 'header', '作者', 'trip', NULL,
                '2026/12/02', NULL, 'uid', ?, 'dt:1'
            )""",
            (_LISTED_BODY,),
        )
        connection.execute("PRAGMA user_version = 2")
        connection.commit()
    return root


def test_migrate_v2_preserves_i1_i2_rows_and_raw_hash(tmp_path: Path) -> None:
    root = _v2_workspace(tmp_path / "v2")
    with connect_database(root / "archive.sqlite3") as connection:
        before_fetches = [
            tuple(row) for row in connection.execute("SELECT * FROM fetch_records ORDER BY id")
        ]
        before_parses = [
            tuple(row) for row in connection.execute("SELECT * FROM parse_records ORDER BY id")
        ]
        before_originals = [
            tuple(row)
            for row in connection.execute(
                """SELECT id, parse_id, post_id, ordinal, original_number, number_raw,
                          header_raw, name_raw, trip, email, datetime_raw, datetime_iso,
                          uid, body, locator, deleted FROM post_observations"""
            )
        ]
        before_listed = [tuple(row) for row in connection.execute("SELECT * FROM listed_posts")]

    assert migrate_workspace(root) is True

    workspace = Workspace.open(root)
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert [
            tuple(row) for row in connection.execute("SELECT * FROM fetch_records ORDER BY id")
        ] == before_fetches
        assert [
            tuple(row) for row in connection.execute("SELECT * FROM parse_records ORDER BY id")
        ] == before_parses
        assert [
            tuple(row)
            for row in connection.execute(
                """SELECT id, parse_id, post_id, ordinal, original_number, number_raw,
                          header_raw, name_raw, trip, email, datetime_raw, datetime_iso,
                          uid, body, locator, deleted FROM post_observations"""
            )
        ] == before_originals
        assert [
            tuple(row)
            for row in connection.execute("SELECT id, parse_id, body, locator FROM listed_posts")
        ] == [(1, 2, _LISTED_BODY, "dt:1")]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert (
            connection.execute("SELECT body_state FROM post_observations WHERE id = 1").fetchone()[
                0
            ]
            == "present"
        )
        assert (
            connection.execute("SELECT body_state FROM listed_posts WHERE id = 1").fetchone()[0]
            == "present"
        )
    assert before_listed[0][13] == _LISTED_BODY
    artifact = workspace.get_artifact(hashlib.sha256(_RAW).hexdigest())
    assert artifact is not None
    assert RawStore(root).read(artifact.sha256) == _RAW
    assert migrate_workspace(root) is False


def test_failed_v2_to_v3_migration_rolls_back_every_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _v2_workspace(tmp_path / "rollback")
    assert hasattr(database, "_create_v3_tables"), "the v3 migration entry point must exist"

    def fail_after_ddl(connection: sqlite3.Connection) -> None:
        connection.execute("ALTER TABLE post_observations ADD COLUMN body_state TEXT")
        connection.execute("CREATE TABLE i3_partial_table (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated v3 migration failure")

    monkeypatch.setattr(database, "_create_v3_tables", fail_after_ddl)
    with pytest.raises(sqlite3.OperationalError, match="simulated v3 migration failure"):
        migrate_workspace(root)

    with connect_database(root / "archive.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        names = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "i3_partial_table" not in names
        assert "body_state" not in {
            str(row[1]) for row in connection.execute("PRAGMA table_info(post_observations)")
        }
        assert connection.execute("SELECT COUNT(*) FROM post_observations").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM listed_posts").fetchone()[0] == 1
