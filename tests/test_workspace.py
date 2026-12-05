import hashlib
import shutil
import sqlite3
from pathlib import Path

import pytest

from aaarchive.acquisition import AcquisitionService
from aaarchive.database import connect_database
from aaarchive.errors import ArtifactIntegrityError, UnsupportedSchemaError, WorkspaceConflictError
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace


@pytest.mark.integration
def test_workspace_initialization_is_repeatable_and_uses_schema_v6(tmp_path: Path) -> None:
    root = tmp_path / "作品 α"

    workspace = Workspace.init(root, "テスト作品")
    repeated = Workspace.init(root, "テスト作品")

    assert repeated.project == workspace.project
    assert workspace.db_path.name == "archive.sqlite3"
    assert all((root / name).is_dir() for name in ("raw", "exports", "reports"))
    assert workspace.status().project.name == "テスト作品"
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    root.rename(tmp_path / "移動後 α")
    assert Workspace.open(tmp_path / "移動後 α").project == workspace.project

    with pytest.raises(WorkspaceConflictError):
        Workspace.init(root.parent / "移動後 α", "別の作品")


@pytest.mark.integration
def test_workspace_refuses_a_newer_database_schema(tmp_path: Path) -> None:
    root = tmp_path / "future"
    root.mkdir()
    db_path = root / "archive.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version = 7")

    with pytest.raises(UnsupportedSchemaError):
        Workspace.init(root, "作品")

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
        assert (
            connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            == []
        )


@pytest.mark.integration
def test_workspace_refuses_unversioned_database_objects_without_overwrite(
    tmp_path: Path,
) -> None:
    root = tmp_path / "existing"
    root.mkdir()
    db_path = root / "archive.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE VIEW existing_view AS SELECT 1 AS value")

    with pytest.raises(UnsupportedSchemaError):
        Workspace.init(root, "作品")

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.execute(
            "SELECT type, name FROM sqlite_master WHERE name = 'existing_view'"
        ).fetchone() == ("view", "existing_view")


@pytest.mark.integration
def test_source_seed_deduplicates_url_fragment_variants(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")

    first = workspace.add_source("https://example.test/index#top", "aggregator_index")
    repeated = workspace.add_source("https://example.test/index")

    assert repeated.id == first.id
    assert first.url == "https://example.test/index"
    assert workspace.status().source_count == 1


@pytest.mark.integration
def test_local_import_reuses_identical_content_and_tracks_changed_content(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "まとめ.html"
    original = b"<html>AA\r\n  text</html>"
    source.write_bytes(original)
    service = AcquisitionService(workspace)

    first = service.import_file(source, source_url="https://example.test/index")
    reused = service.import_file(source, source_url="https://example.test/index")

    assert first.artifact_path is not None
    assert first.sha256 is not None
    assert first.status == "succeeded"
    assert first.fetch_id == reused.fetch_id
    assert reused.reused is True
    assert first.sha256 == hashlib.sha256(original).hexdigest()
    assert first.size_bytes == len(original)
    assert first.artifact_path == f"raw/{first.sha256}.bin"
    raw_store = RawStore(workspace.root)
    assert raw_store.read(first.sha256) == original

    moved_root = tmp_path / "移動した作品"
    shutil.move(str(workspace.root), moved_root)
    assert RawStore(moved_root).read(first.sha256) == original
    moved = Workspace.open(moved_root)

    changed = b"<html>updated</html>"
    source.write_bytes(changed)
    third = AcquisitionService(moved).import_file(source, source_url="https://example.test/index")

    assert third.status == "succeeded"
    assert third.reused is False
    assert third.fetch_id != first.fetch_id
    assert third.sha256 == hashlib.sha256(changed).hexdigest()
    assert moved.status().successful_fetches == 2
    assert moved.status().artifact_count == 2


@pytest.mark.integration
def test_import_name_is_recorded_but_not_used_as_an_identity_key(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    first_source = tmp_path / "index.html"
    renamed_source = tmp_path / "renamed.html"
    first_source.write_bytes(b"same source body")
    renamed_source.write_bytes(b"same source body")
    service = AcquisitionService(workspace)

    first = service.import_file(first_source, source_url="https://example.test/index")
    repeated = service.import_file(renamed_source, source_url="https://example.test/index")

    assert repeated.reused is True
    assert repeated.fetch_id == first.fetch_id
    with connect_database(workspace.db_path) as connection:
        row = connection.execute("SELECT import_name FROM fetch_records").fetchone()
    assert row["import_name"] == "index.html"


@pytest.mark.integration
@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_damaged_existing_raw_artifact_is_rejected_without_overwrite(
    tmp_path: Path, damage: str
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "page.html"
    source.write_bytes(b"original")
    result = AcquisitionService(workspace).import_file(source)
    assert result.artifact_path is not None
    assert result.sha256 is not None
    raw_path = workspace.root / result.artifact_path
    if damage == "missing":
        raw_path.unlink()
    else:
        raw_path.write_bytes(b"tampered")

    with pytest.raises(ArtifactIntegrityError):
        RawStore(workspace.root).read(result.sha256)
    failed = AcquisitionService(workspace).import_file(source)

    if damage == "corrupt":
        assert raw_path.read_bytes() == b"tampered"
    else:
        assert not raw_path.exists()
    assert failed.status == "failed"
    assert failed.error_kind == "artifact_integrity_error"
    assert workspace.status().successful_fetches == 1
    assert workspace.status().failed_fetches == 1


@pytest.mark.integration
def test_failed_fetch_record_never_points_to_a_raw_artifact(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")

    result = AcquisitionService(workspace).import_file(tmp_path / "missing.html")

    assert result.status == "failed"
    assert result.fetch_id is not None
    assert result.sha256 is None
    assert result.error_kind == "file_not_found"
    assert workspace.status().failed_fetches == 1
    with connect_database(workspace.db_path) as connection:
        row = connection.execute(
            "SELECT status, artifact_sha256 FROM fetch_records WHERE id = ?",
            (result.fetch_id,),
        ).fetchone()
    assert tuple(row) == ("failed", None)


@pytest.mark.integration
def test_database_failure_does_not_register_a_successful_artifact(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "page.html"
    source.write_bytes(b"body")
    with connect_database(workspace.db_path) as connection:
        with connection:
            connection.execute(
                """CREATE TRIGGER reject_fetch BEFORE INSERT ON fetch_records
                   BEGIN SELECT RAISE(ABORT, 'forced failure'); END"""
            )

    with pytest.raises(sqlite3.IntegrityError):
        AcquisitionService(workspace).import_file(source)

    raw_path = workspace.root / "raw" / f"{hashlib.sha256(b'body').hexdigest()}.bin"
    assert raw_path.read_bytes() == b"body"
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM fetch_records").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM raw_artifacts").fetchone()[0] == 0


@pytest.mark.integration
def test_local_import_records_missing_and_oversized_files(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "large.html"
    source.write_bytes(b"12345")

    missing = AcquisitionService(workspace).import_file(tmp_path / "missing.html")
    oversized = AcquisitionService(workspace, max_bytes=4).import_file(source)

    assert missing.error_kind == "file_not_found"
    assert oversized.status == "failed"
    assert oversized.error_kind == "size_limit_exceeded"
    assert workspace.status().successful_fetches == 0
    assert workspace.status().failed_fetches == 2
