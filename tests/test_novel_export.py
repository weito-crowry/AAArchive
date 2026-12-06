import hashlib
import json
from pathlib import Path
from typing import cast

import pytest
from test_cli import run_cli
from test_curation import _fixture, _order

from aaarchive.curation.novel_export import NovelExportService
from aaarchive.curation.projection import CurationProjection
from aaarchive.curation.service import CurationService
from aaarchive.database import connect_database
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace


def _created(workspace: Workspace) -> tuple[CurationService, int, int, int, int]:
    service = CurationService(workspace)
    run = service.create(
        classification_run_id=1,
        semantic_result_ids=(1, 2),
        article_order=_order(),
    )
    with connect_database(workspace.db_path) as connection:
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items "
                "WHERE curation_run_id=? AND listed_post_id IS NOT NULL",
                (run.id,),
            )
        }
        source_id = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=203",
                (run.id,),
            ).fetchone()[0]
        )
        episode_id = int(
            connection.execute(
                "SELECT id FROM curation_episodes WHERE curation_run_id=? "
                "AND source_article_parse_id=2",
                (run.id,),
            ).fetchone()[0]
        )
    return service, run.id, episode_id, items[101], source_id


@pytest.mark.unit
def test_episode_document_preserves_multispan_correction_and_source_metadata(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "workspace")
    body = "  AA\t\u672c\u6587\uff21\n\u7d9a\u304d  "
    with connect_database(workspace.db_path) as connection:
        connection.execute("UPDATE post_observations SET body=? WHERE id=1", (body,))
        connection.commit()
    service, run_id, episode_id, target_id, source_id = _created(workspace)
    source_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    replacement = " \u3000\t\n\u8a02\u6b63\n\t\u3000 "
    service.apply(
        curation_run_id=run_id,
        expected_revision=0,
        actor_label="fixture-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [target_id],
                "acceptance": "included",
                "role": "bonus",
                "section": "main",
                "reason": "fixture included for export",
            },
            {
                "type": "item_spans_set",
                "item_id": target_id,
                "body_sha256": source_sha,
                "spans": [
                    {"start_cp": 0, "end_cp": 8},
                    {"start_cp": 9, "end_cp": len(body)},
                ],
            },
            {
                "type": "relation_add",
                "source_item_id": source_id,
                "target_item_id": target_id,
                "relation_type": "correction",
                "status": "applied",
                "reason": "fixture correction evidence",
                "evidence_observation_ids": [2],
                "target_body_sha256": source_sha,
                "target_start_cp": 5,
                "target_end_cp": 6,
                "replacement_kind": "literal",
                "replacement_text": replacement,
            },
        ),
    )

    exporter = NovelExportService(workspace)
    with connect_database(workspace.db_path) as connection:
        document = exporter.episode_document(connection, run_id, episode_id, revision=1)
        projected = CurationProjection(workspace).projection(
            run_id, episode_id=episode_id, body_item_id=target_id, body_chars=12_000
        )

    main_items = cast(list[dict[str, object]], document["main_items"])
    item = main_items[0]
    body_data = cast(dict[str, object], item["body"])
    segments = cast(list[dict[str, object]], body_data["segments"])
    expected_segments = [body[:5] + replacement + body[6:8], body[9:]]
    effective = "".join(expected_segments)
    assert item["role"] == "bonus"
    assert item["reason"] == "fixture included for export"
    assert item["source"] == {
        "article_parse_id": 2,
        "article_ordinal": 1,
        "post_parse_id": 1,
        "post_ordinal": 1,
        "post_observation_id": 1,
        "original_post_id": 10,
        "original_post_number": 1,
        "datetime_iso": None,
        "datetime_raw": "2026/12/05",
    }
    assert [segment["start_cp"] for segment in segments] == [0, 9]
    assert [segment["end_cp"] for segment in segments] == [8, len(body)]
    assert [segment["effective_text"] for segment in segments] == expected_segments
    assert body_data["source_sha256"] == source_sha
    assert body_data["effective_text"] == effective
    assert body_data["effective_sha256"] == hashlib.sha256(effective.encode("utf-8")).hexdigest()
    projection_items = cast(list[dict[str, object]], projected["items"])
    assert body_data["effective_text"] == cast(dict[str, object], projected["body_chunk"])["text"]
    assert projection_items[0]["source_body_sha256"] == source_sha
    relations = cast(list[dict[str, object]], item["relations"])
    correction = next(row for row in relations if row["relation_type"] == "correction")
    assert correction["reason"] == "fixture correction evidence"
    assert correction["evidence"] == {"observation_ids": [2]}
    assert correction["evidence_observation_ids"] == [2]
    assert document["relation_status_counts"] == {"applied": 1, "rejected": 0, "pending": 0}


@pytest.mark.unit
def test_episode_document_keeps_partial_and_unresolved_items_in_diagnostics(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "workspace")
    service, run_id, episode_id, included_id, _source_id = _created(workspace)
    with connect_database(workspace.db_path) as connection:
        pending_id = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? AND listed_post_id=102",
                (run_id,),
            ).fetchone()[0]
        )
        excluded_id = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? AND listed_post_id=103",
                (run_id,),
            ).fetchone()[0]
        )
    service.apply(
        curation_run_id=run_id,
        expected_revision=0,
        actor_label="fixture-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [included_id],
                "acceptance": "included",
                "role": "main",
                "section": "main",
                "reason": "fixture included",
            },
            {
                "type": "items_update",
                "item_ids": [excluded_id],
                "acceptance": "excluded",
                "role": "other",
                "section": "none",
                "reason": "fixture excluded",
            },
            {
                "type": "items_move",
                "item_ids": [excluded_id],
                "episode_id": episode_id,
                "section": "main",
                "role": "other",
                "acceptance": "excluded",
                "reason": "fixture move into diagnostic scope",
            },
        ),
    )
    with connect_database(workspace.db_path) as connection:
        connection.execute("UPDATE post_observations SET body='changed fixture' WHERE id=1")
        connection.commit()

    with connect_database(workspace.db_path) as connection:
        document = NovelExportService(workspace).episode_document(
            connection, run_id, episode_id, revision=1
        )

    completeness = cast(dict[str, object], document["completeness"])
    counts = cast(dict[str, object], document["counts"])
    diagnostics = cast(list[dict[str, object]], document["diagnostics"])
    assert completeness["source_status"] == "partial"
    assert completeness["article_coverage"] == "complete"
    assert counts["pending"] == 1
    assert counts["held"] == 2
    assert counts["excluded"] == 1
    assert counts["stale"] == 1
    assert document["main_items"] == []
    assert {row["item_id"] for row in diagnostics} == {included_id, pending_id, excluded_id}
    assert all("body" not in row for row in diagnostics)


@pytest.mark.unit
def test_export_writes_one_manifest_and_numeric_episode_files_with_hashes(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "workspace")
    _service, run_id, _episode_id, _item_id, _source_id = _created(workspace)
    output = tmp_path / "exports" / "all"
    output.parent.mkdir()

    result = NovelExportService(workspace).export(run_id, expected_revision=0, output_dir=output)

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert result["revision"] == 0
    assert manifest["schema_version"] == 1
    assert manifest["curation_run_id"] == run_id
    assert manifest["episode_count"] == 2
    assert manifest["exported_episode_count"] == 2
    assert manifest["relation_status_counts"] == {"applied": 0, "rejected": 0, "pending": 0}
    entries = cast(list[dict[str, object]], manifest["files"])
    assert [entry["file"] for entry in entries] == [
        "episode-0001.json",
        "episode-0002.json",
    ]
    for entry in entries:
        name = str(entry["file"])
        content = (output / name).read_bytes()
        assert hashlib.sha256(content).hexdigest() == entry["sha256"]
        document = json.loads(content.decode("utf-8"))
        assert document["curation_run_id"] == run_id
        assert document["revision"] == 0
        assert "fictional article" not in name


@pytest.mark.unit
def test_export_can_select_one_episode_and_reports_revision_conflicts(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "workspace")
    _service, run_id, episode_id, _item_id, _source_id = _created(workspace)
    selected_output = tmp_path / "exports" / "one"
    selected_output.parent.mkdir()

    result = NovelExportService(workspace).export(
        run_id, expected_revision=0, output_dir=selected_output, episode_id=episode_id
    )

    manifest = json.loads((selected_output / "manifest.json").read_text(encoding="utf-8"))
    assert result["exported_episode_count"] == 1
    assert manifest["episode_count"] == 2
    assert manifest["exported_episode_count"] == 1
    assert manifest["episodes"][0]["id"] == episode_id
    assert len(list(selected_output.glob("episode-*.json"))) == 1

    conflict = tmp_path / "exports" / "conflict"
    with pytest.raises(InputValidationError, match="does not match current revision"):
        NovelExportService(workspace).export(
            run_id, expected_revision=1, output_dir=conflict, episode_id=episode_id
        )
    assert not conflict.exists()


@pytest.mark.unit
def test_export_manifest_includes_run_wide_unassigned_diagnostics(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    service, run_id, _episode_id, _item_id, unassigned_id = _created(workspace)
    service.apply(
        curation_run_id=run_id,
        expected_revision=0,
        actor_label="fixture-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [unassigned_id],
                "acceptance": "excluded",
                "role": "other",
                "section": "none",
                "reason": "fixture excluded unassigned item",
            },
        ),
    )
    output = tmp_path / "exports" / "all"
    output.parent.mkdir()

    NovelExportService(workspace).export(run_id, expected_revision=1, output_dir=output)

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    run_counts = cast(dict[str, int], manifest["run_counts"])
    run_items = cast(dict[str, int], manifest["run_item_counts"])
    unassigned = cast(list[dict[str, object]], manifest["unassigned_diagnostics"])
    diagnostic = next(item for item in unassigned if item["item_id"] == unassigned_id)
    assert run_counts["excluded"] == run_items["excluded"]
    assert run_counts["unassigned"] == run_items["unassigned"]
    assert diagnostic["acceptance"] == "excluded"
    assert diagnostic["reason"] == "fixture excluded unassigned item"
    assert "body" not in diagnostic


@pytest.mark.unit
def test_export_never_overwrites_destination_and_cleans_failed_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _fixture(tmp_path / "workspace")
    _service, run_id, _episode_id, _item_id, _source_id = _created(workspace)
    destination = tmp_path / "existing"
    destination.mkdir()
    sentinel = destination / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    with pytest.raises(InputValidationError, match="already exists"):
        NovelExportService(workspace).export(run_id, expected_revision=0, output_dir=destination)
    assert sentinel.read_text(encoding="utf-8") == "keep"

    failing_output = tmp_path / "failed"

    def fail_write(_self: NovelExportService, _path: Path, _payload: bytes) -> None:
        raise OSError("fixture write failure")

    monkeypatch.setattr(NovelExportService, "_write_bytes", fail_write)
    with pytest.raises(WorkspaceError, match="could not be written"):
        NovelExportService(workspace).export(run_id, expected_revision=0, output_dir=failing_output)
    assert not failing_output.exists()
    assert list(tmp_path.glob(".failed.tmp-*")) == []


@pytest.mark.integration
def test_cli_curation_export_writes_revisioned_manifest_and_episode_files(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "workspace")
    _service, run_id, episode_id, _item_id, _source_id = _created(workspace)
    output = tmp_path / "cli-export"

    result = run_cli(
        "curation",
        "export",
        "--workspace",
        str(workspace.root),
        "--curation-run-id",
        str(run_id),
        "--expected-revision",
        "0",
        "--episode-id",
        str(episode_id),
        "--output",
        str(output),
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "succeeded"
    assert payload["exported_episode_count"] == 1
    assert (
        payload["run_counts"]["total_items"]
        == payload["run_counts"]["included"]
        + payload["run_counts"]["excluded"]
        + payload["run_counts"]["pending"]
    )
    assert (output / "manifest.json").is_file()
    assert result.stderr == ""
