import hashlib
import sqlite3
from pathlib import Path

import pytest

from aaarchive import database
from aaarchive.database import connect_database
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace, migrate_workspace

_RAW = b"<html><body>fictional-schema-v4</body></html>"
_LEGACY_TABLES = (
    "fetch_records",
    "parse_records",
    "post_observations",
    "listed_posts",
    "match_runs",
    "match_candidates",
    "match_decisions",
)
_V4_TABLES = (
    "classification_listed_candidates",
    "classification_listed_items",
    "classification_post_observations",
    "post_classifications",
    "classification_run_articles",
    "classification_runs",
    "author_identity_aliases",
    "author_identities",
)
_V5_TABLES = ("semantic_results", "semantic_task_context", "semantic_tasks")
_V6_TABLES = (
    "curation_revisions",
    "curation_author_overrides",
    "curation_relations",
    "curation_item_spans",
    "curation_items",
    "curation_seed_semantic_results",
    "curation_seed_candidates",
    "curation_seed_items",
    "curation_episodes",
    "curation_episode_articles",
    "curation_run_semantic_results",
    "curation_runs",
)


def _legacy_v3_workspace(root: Path) -> Path:
    workspace = Workspace.init(root, "架空 schema v4 移行fixture")
    artifact = RawStore(root).store(_RAW)
    with connect_database(workspace.db_path) as connection:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version == 7:
            connection.execute("DROP TABLE author_identity_cap_aliases")
            for table in _V6_TABLES:
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            for table in (*_V5_TABLES, *_V4_TABLES):
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            connection.execute("PRAGMA user_version = 3")
        elif version != 3:
            raise AssertionError(f"expected a fresh v3 or v6 workspace, found {version}")
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        for fetch_id, url in (
            (1, "https://board.example.test/thread/7"),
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
                    workspace.project.id,
                    url,
                    url,
                    "2026-12-04T00:00:01+00:00",
                    "2026-12-04T00:00:02+00:00",
                    artifact.sha256,
                ),
            )
        connection.execute(
            """INSERT INTO parse_records VALUES (
                1, 1, ?, 'https://board.example.test/thread/7',
                'https://board.example.test/thread/7', 'fictional_thread', '1', 'thread',
                '架空thread', 'utf-8', 'http_charset', 'thread-fingerprint',
                'partial', 1, '2026-12-04T00:00:03+00:00'
            )""",
            (artifact.sha256,),
        )
        connection.execute(
            """INSERT INTO parse_records VALUES (
                2, 2, ?, 'https://aggregate.example.test/article/1',
                'https://aggregate.example.test/article/1', 'fictional_article', '1',
                'aggregator_article', '架空記事', 'utf-8', 'http_charset',
                'article-fingerprint', 'succeeded', 1, '2026-12-04T00:00:04+00:00'
            )""",
            (artifact.sha256,),
        )
        connection.execute(
            "INSERT INTO boards VALUES (1, 'fictional', 'board-a', 'https://board.example.test/')"
        )
        connection.execute(
            """INSERT INTO threads VALUES (
                1, 1, '7', '架空thread', 'https://board.example.test/thread/7'
            )"""
        )
        connection.execute(
            """INSERT INTO thread_observations VALUES (
                1, 1, 1, '架空thread', 'https://board.example.test/thread/7', '7', '{}'
            )"""
        )
        connection.execute("INSERT INTO posts VALUES (1, 1, 7)")
        connection.execute(
            """INSERT INTO post_observations (
                id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator,
                deleted, body_state
            ) VALUES (
                1, 1, 1, 1, 7, '7', 'fictional header', '作者', 'fictional-trip',
                NULL, '2026/12/04', '2026-12-04T00:00:00+00:00', 'fictional-uid',
                'fictional original body', 'a:7', 0, 'present'
            )"""
        )
        connection.execute(
            """INSERT INTO aggregate_articles VALUES (
                1, 'fictional', '1', 'https://aggregate.example.test/article/1'
            )"""
        )
        connection.execute(
            """INSERT INTO article_observations VALUES (
                1, 2, 1, '架空記事', NULL, NULL, '{}'
            )"""
        )
        connection.execute(
            """INSERT INTO listed_posts (
                id, parse_id, article_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator, body_state
            ) VALUES (
                1, 2, 1, 1, 7, '7', 'fictional header', '作者', 'fictional-trip',
                NULL, '2026/12/04', NULL, 'fictional-uid', 'fictional listed body',
                'dt:1', 'present'
            )"""
        )
        connection.execute(
            """INSERT INTO match_runs (
                id, project_id, article_parse_id, candidate_parse_ids_json, rules_revision,
                input_fingerprint, status, summary_json, created_at
            ) VALUES (
                1, ?, 2, '[1]', 'i3-match-3', 'match-fingerprint', 'succeeded',
                '{"matched":1}', '2026-12-04T00:00:05+00:00'
            )""",
            (workspace.project.id,),
        )
        connection.execute(
            """INSERT INTO match_candidates (
                id, match_run_id, listed_post_id, post_observation_id, mechanical_status,
                evidence_json, created_at
            ) VALUES (
                1, 1, 1, 1, 'matched',
                '{"conflicts":[],"observation_ids":[1]}',
                '2026-12-04T00:00:06+00:00'
            )"""
        )
        connection.execute(
            """INSERT INTO match_decisions (
                id, match_candidate_id, decision, actor, reason, revision, created_at
            ) VALUES (1, 1, 'adopt', 'human', 'fixture decision', 1,
                      '2026-12-04T00:00:07+00:00')"""
        )
        connection.commit()
    return root


def _legacy_snapshot(connection: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in _LEGACY_TABLES
    }


def test_v3_migration_preserves_i1_i2_i3_and_raw_hash(tmp_path: Path) -> None:
    root = _legacy_v3_workspace(tmp_path / "v3")
    db_path = root / "archive.sqlite3"
    with connect_database(db_path) as connection:
        before = _legacy_snapshot(connection)

    assert migrate_workspace(root) is True

    workspace = Workspace.open(root)
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert _legacy_snapshot(connection) == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        table_names = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert set(_V4_TABLES) <= table_names
        assert set(_V5_TABLES) <= table_names
        assert set(_V6_TABLES) <= table_names
    assert RawStore(root).read(hashlib.sha256(_RAW).hexdigest()) == _RAW
    assert migrate_workspace(root) is False


def test_failed_v3_to_v4_migration_rolls_back_ddl_and_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _legacy_v3_workspace(tmp_path / "rollback")
    with connect_database(root / "archive.sqlite3") as connection:
        before = _legacy_snapshot(connection)
    assert hasattr(database, "_create_v4_tables")

    def fail_after_ddl(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE i4_partial_table (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated v4 migration failure")

    monkeypatch.setattr(database, "_create_v4_tables", fail_after_ddl)
    with pytest.raises(sqlite3.OperationalError, match="simulated v4 migration failure"):
        migrate_workspace(root)

    with connect_database(root / "archive.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        assert _legacy_snapshot(connection) == before
        table_names = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "i4_partial_table" not in table_names
        assert not set(_V4_TABLES) & table_names
        assert not set(_V5_TABLES) & table_names


def test_new_workspace_uses_schema_v6(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "new", "架空の新規fixture")
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert (
            connection.execute(
                """SELECT COUNT(*) FROM sqlite_master
               WHERE type='table' AND name IN ('author_identities','classification_runs')"""
            ).fetchone()[0]
            == 2
        )
