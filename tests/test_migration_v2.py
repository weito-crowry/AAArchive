import sqlite3
from pathlib import Path

import pytest

from aaarchive import database
from aaarchive.database import connect_database
from aaarchive.errors import UnsupportedSchemaError
from aaarchive.models import FetchRecord, SourceSeed
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace, migrate_workspace

_V2_TABLES = (
    "source_link_candidates",
    "listed_posts",
    "aggregate_index_entries",
    "article_observations",
    "aggregate_articles",
    "post_references",
    "post_observations",
    "posts",
    "board_index_entries",
    "thread_observations",
    "threads",
    "boards",
    "parse_diagnostics",
    "parse_records",
)
_V3_TABLES = (
    "match_decisions",
    "match_candidates",
    "match_runs",
    "candidate_evidence",
    "discovery_candidates",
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


def _v1_workspace(tmp_path: Path) -> tuple[Path, SourceSeed, FetchRecord, bytes, str]:
    root = tmp_path / "archive"
    workspace = Workspace.init(root, "移行試験")
    seed = workspace.add_source("https://example.test/index", "aggregator_index")
    content = b"<html><body>original-v1</body></html>"
    artifact = RawStore(root).store(content)
    fetch = workspace.record_fetch(
        source_kind="local_file",
        requested_url=seed.url,
        final_url=seed.url,
        import_name="saved.html",
        started_at="2026-12-02T00:00:00+00:00",
        finished_at="2026-12-02T00:00:01+00:00",
        status="succeeded",
        artifact=artifact,
        content_type="text/html; charset=utf-8",
        charset_hint="utf-8",
    )
    with connect_database(workspace.db_path) as connection:
        connection.execute("DROP TABLE author_identity_cap_aliases")
        for table in _V6_TABLES + _V5_TABLES + _V4_TABLES + _V3_TABLES + _V2_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 1")
    return root, seed, fetch, content, artifact.relative_path


def test_migrate_v1_preserves_i1_records_and_raw_bytes(tmp_path: Path) -> None:
    root, seed, fetch, content, relative_path = _v1_workspace(tmp_path)

    migrated = migrate_workspace(root)

    assert migrated is True
    workspace = Workspace.open(root)
    assert workspace.get_fetch(fetch.id) == fetch
    assert workspace.add_source(seed.url, seed.kind) == seed
    assert fetch.artifact_sha256 is not None
    artifact = workspace.get_artifact(fetch.artifact_sha256)
    assert artifact is not None
    assert artifact.relative_path == relative_path
    assert RawStore(root).read(fetch.artifact_sha256) == content
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert connection.execute("SELECT COUNT(*) FROM parse_records").fetchone()[0] == 0


def test_migrate_v3_is_idempotent(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "移行済み")

    assert migrate_workspace(workspace.root) is False
    assert Workspace.open(workspace.root).project == workspace.project


def test_failed_v1_migration_rolls_back_schema_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _, _, _ = _v1_workspace(tmp_path)

    def fail_after_first_table(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE parse_records (id INTEGER PRIMARY KEY)")
        raise sqlite3.OperationalError("simulated migration failure")

    monkeypatch.setattr(database, "_create_v2_tables", fail_after_first_table)
    with pytest.raises(sqlite3.OperationalError, match="simulated migration failure"):
        migrate_workspace(root)

    with connect_database(root / "archive.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "parse_records" not in tables
        assert connection.execute("SELECT COUNT(*) FROM fetch_records").fetchone()[0] == 1


def test_unknown_schema_is_rejected_without_changes(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "未知schema")
    with connect_database(workspace.db_path) as connection:
        connection.execute("PRAGMA user_version = 77")

    with pytest.raises(UnsupportedSchemaError):
        migrate_workspace(workspace.root)

    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 77
