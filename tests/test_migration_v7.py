import sqlite3
from pathlib import Path

import pytest

from aaarchive import database
from aaarchive.classification.service import ClassificationService
from aaarchive.database import SCHEMA_VERSION, connect_database
from aaarchive.workspace import Workspace, migrate_workspace


def _seed_snapshot_rows(workspace: Workspace) -> None:
    identity = ClassificationService(workspace).create_author_identity(
        label="fixture author",
        trip_aliases=("fixture-trip",),
        configured_by="user",
        evidence="fixture identity evidence",
    )
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO classification_runs (
                id, project_id, author_identity_id, input_fingerprint, rules_version,
                article_coverage, original_thread_parse_ids_json, article_parse_ids_json,
                selected_match_run_ids_json, active_decisions_fingerprint, status,
                summary_json, created_at
            ) VALUES (1, ?, ?, ?, 'fixture', 'partial', '[]', '[]', '[]', ?, 'succeeded',
                      '{}', '2026-12-08T00:00:00+00:00')""",
            (workspace.project.id, identity.id, "a" * 64, "b" * 64),
        )
        connection.execute(
            """INSERT INTO post_classifications (
                id, classification_run_id, subject_key, actor_status, actor_origin,
                actor_reason, listing_status, listing_origin, listing_reason, work_belonging,
                work_origin, work_reason, post_kind, post_kind_origin, kind_reason,
                acceptance, acceptance_origin, acceptance_reason, evidence_json
            ) VALUES (1, 1, 'fixture:1', 'unknown', 'default', 'fixture', 'unknown',
                      'default', 'fixture', 'unknown', 'default', 'fixture', 'unknown',
                      'default', 'fixture', 'pending', 'default', 'fixture', '{}')"""
        )
        connection.execute(
            """INSERT INTO semantic_tasks (
                id, classification_run_id, classification_post_id, task_fingerprint,
                agent_profile, rubric_version, task_contract_version, context_window,
                input_json, created_at
            ) VALUES (1, 1, 1, ?, 'fixture-agent', 'fixture-rubric', 'fixture-contract',
                      0, '{}', '2026-12-08T00:00:00+00:00')""",
            ("c" * 64,),
        )
        connection.execute(
            """INSERT INTO semantic_results (
                id, semantic_task_id, task_fingerprint, result_fingerprint, work_belonging,
                work_reason, post_kind, kind_reason, evidence_refs_json, actor_label,
                agent_profile, rubric_version, created_at
            ) VALUES (1, 1, ?, ?, 'unknown', 'fixture', 'unknown', 'fixture', '[]',
                      'fixture-agent', 'fixture-agent', 'fixture-rubric',
                      '2026-12-08T00:00:00+00:00')""",
            ("c" * 64, "d" * 64),
        )
        connection.execute(
            """INSERT INTO curation_runs (
                id, project_id, classification_run_id, input_fingerprint, rules_version,
                input_json, source_status, article_coverage, summary_json, created_by,
                current_revision, created_at
            ) VALUES (1, ?, 1, ?, 'fixture', '{}', 'succeeded', 'partial', '{}',
                      'fixture-user', 0, '2026-12-08T00:00:00+00:00')""",
            (workspace.project.id, "e" * 64),
        )
        connection.commit()


def _rows_by_table(connection: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    tables = sorted(
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    )
    return {
        table: [tuple(row) for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
        for table in tables
    }


def _downgrade_to_v6(workspace: Workspace) -> None:
    with connect_database(workspace.db_path) as connection:
        connection.execute("DROP TABLE author_identity_cap_aliases")
        connection.execute("PRAGMA user_version = 6")
        connection.commit()


def test_v6_to_v7_preserves_trip_and_classification_semantic_curation_snapshots(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "schema v7 migration fixture")
    _seed_snapshot_rows(workspace)
    _downgrade_to_v6(workspace)
    with connect_database(workspace.db_path) as connection:
        before = _rows_by_table(connection)

    assert migrate_workspace(workspace.root) is True

    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 7
        after = _rows_by_table(connection)
        assert {name: rows for name, rows in after.items() if name in before} == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert (
            connection.execute(
                "SELECT exact_value FROM author_identity_aliases WHERE author_identity_id = 1"
            ).fetchone()[0]
            == "fixture-trip"
        )
        assert connection.execute("SELECT COUNT(*) FROM classification_runs").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM semantic_tasks").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM semantic_results").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM curation_runs").fetchone()[0] == 1
    assert migrate_workspace(workspace.root) is False


def test_failed_v6_to_v7_migration_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace.init(tmp_path / "rollback", "schema v7 rollback fixture")
    _downgrade_to_v6(workspace)
    with connect_database(workspace.db_path) as connection:
        before = _rows_by_table(connection)

    def fail_after_ddl(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE cap_alias_partial_fixture (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated v7 migration failure")

    monkeypatch.setattr(database, "_create_v7_tables", fail_after_ddl)
    with pytest.raises(sqlite3.OperationalError, match="simulated v7 migration failure"):
        migrate_workspace(workspace.root)

    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert _rows_by_table(connection) == before
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                "AND name = 'cap_alias_partial_fixture'"
            ).fetchone()[0]
            == 0
        )
