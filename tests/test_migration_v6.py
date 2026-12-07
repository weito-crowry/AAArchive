import sqlite3
from pathlib import Path

import pytest

from aaarchive import database
from aaarchive.database import SCHEMA_VERSION, connect_database
from aaarchive.workspace import Workspace, migrate_workspace

_V6_TABLES = (
    "curation_runs",
    "curation_run_semantic_results",
    "curation_episodes",
    "curation_episode_articles",
    "curation_seed_items",
    "curation_seed_candidates",
    "curation_seed_semantic_results",
    "curation_items",
    "curation_item_spans",
    "curation_relations",
    "curation_author_overrides",
    "curation_revisions",
)


def _downgraded_v5_workspace(root: Path) -> Path:
    workspace = Workspace.init(root, "fictional I5 migration")
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        connection.execute("DROP TABLE author_identity_cap_aliases")
        for table in reversed(_V6_TABLES):
            connection.execute(f'DROP TABLE IF EXISTS "{table}"')
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
    return root


def _old_rows(connection: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    names = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'curation_%' "
            "AND name != 'author_identity_cap_aliases' ORDER BY name"
        )
    ]
    return {
        name: [tuple(row) for row in connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid')]
        for name in names
    }


def test_v5_to_v6_is_atomic_preserves_rows_and_reexecution_is_noop(tmp_path: Path) -> None:
    root = _downgraded_v5_workspace(tmp_path / "workspace")
    with connect_database(root / "archive.sqlite3") as connection:
        before = _old_rows(connection)

    assert migrate_workspace(root) is True

    with connect_database(root / "archive.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert _old_rows(connection) == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert set(_V6_TABLES) <= tables
        assert all(
            connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0
            for table in _V6_TABLES
        )
    assert migrate_workspace(root) is False


def test_failed_v5_to_v6_migration_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _downgraded_v5_workspace(tmp_path / "rollback")
    with connect_database(root / "archive.sqlite3") as connection:
        before = _old_rows(connection)

    def fail_after_ddl(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE curation_partial_fixture (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated v6 migration failure")

    monkeypatch.setattr(database, "_create_v6_tables", fail_after_ddl)
    with pytest.raises(sqlite3.OperationalError, match="simulated v6 migration failure"):
        migrate_workspace(root)

    with connect_database(root / "archive.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
        assert _old_rows(connection) == before
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "curation_partial_fixture" not in tables
        assert not set(_V6_TABLES) & tables


def test_new_workspace_uses_schema_v7(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "new", "fictional schema v7")
    assert SCHEMA_VERSION == 7
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert set(_V6_TABLES) <= tables
        assert "author_identity_cap_aliases" in tables
