import hashlib
import sqlite3
from pathlib import Path

import pytest

from aaarchive import database
from aaarchive.database import SCHEMA_VERSION, connect_database
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace, migrate_workspace

_RAW = b"<html><body>fictional-v4-to-v5-migration</body></html>"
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


def _v4_workspace(root: Path) -> Path:
    workspace = Workspace.init(root, "架空 schema v5 migration fixture")
    artifact = RawStore(root).store(_RAW)
    now = "2026-12-04T00:00:00+00:00"
    with connect_database(workspace.db_path) as connection:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version == 7:
            connection.execute("DROP TABLE author_identity_cap_aliases")
            for table in _V6_TABLES:
                connection.execute(f"DROP TABLE {table}")
            for table in _V5_TABLES:
                connection.execute(f"DROP TABLE {table}")
            connection.execute("PRAGMA user_version = 4")
        elif version != 4:
            raise AssertionError(f"expected fresh v4/v6 workspace, found {version}")
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        connection.execute(
            """INSERT INTO fetch_records (
                id, project_id, source_kind, requested_url, final_url, import_name,
                started_at, finished_at, http_status, content_type, charset_hint,
                artifact_sha256, status, error_kind, error_message
            ) VALUES (1, ?, 'http', 'https://fixture.test/thread',
                'https://fixture.test/thread', NULL, ?, ?, 200, 'text/html', 'utf-8', ?,
                'succeeded', NULL, NULL)""",
            (workspace.project.id, now, now, artifact.sha256),
        )
        connection.execute(
            """INSERT INTO parse_records (
                id, fetch_id, artifact_sha256, requested_url, final_url, adapter_id,
                adapter_revision, page_kind, title, encoding, encoding_source,
                input_fingerprint, status, record_count, created_at
            ) VALUES (1, 1, ?, 'https://fixture.test/thread', 'https://fixture.test/thread',
                'fictional', '1', 'thread', '架空thread', 'utf-8', 'http_charset',
                'fictional-parse-fingerprint', 'partial', 1, ?)""",
            (artifact.sha256, now),
        )
        connection.execute(
            """INSERT INTO author_identities (
                id, project_id, label, configured_by, evidence, config_fingerprint, created_at
            ) VALUES (1, ?, '架空author', 'user', 'fixture evidence', 'identity-fp', ?)""",
            (workspace.project.id, now),
        )
        connection.execute(
            """INSERT INTO classification_runs (
                id, project_id, author_identity_id, input_fingerprint, rules_version,
                article_coverage, original_thread_parse_ids_json, article_parse_ids_json,
                selected_match_run_ids_json, active_decisions_fingerprint, status,
                summary_json, created_at
            ) VALUES (1, ?, 1, 'classification-fp', 'i4a-author-classification-2',
                'unknown', '[1]', '[]', '[]', 'decisions-fp', 'partial', '{"preserved":1}', ?)""",
            (workspace.project.id, now),
        )
        connection.execute(
            """INSERT INTO post_classifications (
                id, classification_run_id, subject_key, post_id, selected_observation_id,
                actor_status, actor_origin, actor_reason, listing_status, listing_origin,
                listing_reason, work_belonging, work_origin, work_reason, post_kind,
                post_kind_origin, kind_reason, acceptance, acceptance_origin,
                acceptance_reason, hold_reason, evidence_json
            ) VALUES (1, 1, 'observation:fixture', NULL, NULL, 'unknown', 'deterministic',
                'fixture actor', 'unknown', 'deterministic', 'fixture listing', 'unknown',
                'deterministic', 'fixture work', 'unknown', 'default', 'fixture kind',
                'pending', 'default', 'fixture acceptance', NULL, '{"kept":true}')"""
        )
        connection.commit()
    return root


def _legacy_rows(connection: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    names = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT LIKE 'semantic_%' AND name NOT LIKE 'curation_%' "
            "AND name != 'author_identity_cap_aliases' ORDER BY name"
        )
    ]
    return {
        name: [tuple(row) for row in connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid')]
        for name in names
    }


def test_v4_to_v6_migration_preserves_i1_to_i4a_and_raw_hash(tmp_path: Path) -> None:
    root = _v4_workspace(tmp_path / "workspace")
    db_path = root / "archive.sqlite3"
    with connect_database(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        before = _legacy_rows(connection)

    assert migrate_workspace(root) is True

    with connect_database(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert _legacy_rows(connection) == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert set(_V5_TABLES) <= tables
        assert set(_V6_TABLES) <= tables
    assert RawStore(root).read(hashlib.sha256(_RAW).hexdigest()) == _RAW
    assert migrate_workspace(root) is False


def test_failed_v4_to_v6_migration_rolls_back_ddl_and_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _v4_workspace(tmp_path / "rollback")
    with connect_database(root / "archive.sqlite3") as connection:
        before = _legacy_rows(connection)

    def fail_after_ddl(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE semantic_partial_fixture (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated v5 migration failure")

    monkeypatch.setattr(database, "_create_v5_tables", fail_after_ddl)
    with pytest.raises(sqlite3.OperationalError, match="simulated v5 migration failure"):
        migrate_workspace(root)

    with connect_database(root / "archive.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        assert _legacy_rows(connection) == before
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "semantic_partial_fixture" not in tables
        assert not set(_V5_TABLES) & tables


def test_new_workspace_uses_schema_v7(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "new", "架空schema v7")
    assert SCHEMA_VERSION == 7
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert set(_V5_TABLES) <= tables
