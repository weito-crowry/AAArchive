import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from aaarchive.classification.semantic_models import (
    SemanticContextPost,
    SemanticResult,
    SemanticTaskDetail,
)
from aaarchive.classification.semantic_service import SemanticClassificationService
from aaarchive.classification.service import ClassificationService
from aaarchive.database import connect_database
from aaarchive.errors import InputValidationError
from aaarchive.mcp.tools import _render_bounded_page, _semantic_task_page
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_RAW = b"<html><body>fictional semantic source only</body></html>"
_NOW = "2026-12-04T00:00:00+00:00"
_WORK = ("target", "other_work", "unrelated", "unknown")
_KIND = ("main", "title", "bonus", "correction", "setting", "notice", "chat", "reader", "unknown")


def _fixture(root: Path, count: int = 9) -> tuple[Workspace, int, tuple[int, ...]]:
    workspace = Workspace.init(root, "架空I4-B semantic fixture")
    artifact = RawStore(root).store(_RAW)
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        connection.execute(
            """INSERT INTO fetch_records (
                project_id, source_kind, requested_url, final_url, import_name, started_at,
                finished_at, http_status, content_type, charset_hint, artifact_sha256,
                status, error_kind, error_message
            ) VALUES (?, 'http', 'https://fixture.test/thread', 'https://fixture.test/thread',
                NULL, ?, ?, 200, 'text/html', 'utf-8', ?, 'succeeded', NULL, NULL)""",
            (workspace.project.id, _NOW, _NOW, artifact.sha256),
        )
        connection.execute(
            """INSERT INTO parse_records (
                fetch_id, artifact_sha256, requested_url, final_url, adapter_id,
                adapter_revision, page_kind, title, encoding, encoding_source,
                input_fingerprint, status, record_count, created_at
            ) VALUES (1, ?, 'https://fixture.test/thread', 'https://fixture.test/thread',
                'fictional', '1', 'thread', '架空スレッド', 'utf-8', 'http_charset',
                'parse-fingerprint-1', 'succeeded', ?, ?)""",
            (artifact.sha256, count, _NOW),
        )
        connection.execute(
            "INSERT INTO boards VALUES (1, 'fixture', 'board', 'https://fixture.test/board')"
        )
        connection.execute(
            "INSERT INTO threads VALUES (1, 1, 'thread', '架空スレッド', 'https://fixture.test/thread')"
        )
        connection.execute(
            """INSERT INTO thread_observations (
                id, parse_id, thread_id, title, observed_url, thread_key_raw, metadata_json
            ) VALUES (1, 1, 1, '架空スレッド', 'https://fixture.test/thread', 'thread', '{}')"""
        )
        for ordinal in range(1, count + 1):
            post_id = 100 + ordinal
            body = "" if ordinal == 5 else f" AA {ordinal}\n  fixture body  "
            trip = (
                "trip-author"
                if ordinal in {1, 3, count}
                else (None if ordinal == 2 else "trip-other")
            )
            connection.execute("INSERT INTO posts VALUES (?, 1, ?)", (post_id, 9000 + ordinal))
            connection.execute(
                """INSERT INTO post_observations (
                    id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator,
                    deleted, body_state
                ) VALUES (?, 1, ?, ?, ?, ?, 'fixture header', 'Fictional', ?, NULL,
                    '2026/12/04(weekday) 00:00:00', NULL, ?, ?, ?, 0, ?)""",
                (
                    ordinal,
                    post_id,
                    ordinal,
                    9000 + ordinal,
                    str(9000 + ordinal),
                    trip,
                    f"uid-{ordinal}",
                    body,
                    f"a:{9000 + ordinal}",
                    "empty" if not body else "present",
                ),
            )
        connection.commit()

    identity = ClassificationService(workspace).create_author_identity(
        label="Fictional author",
        trip_aliases=("trip-author",),
        configured_by="user",
        evidence="fictional exact trip fixture",
    )
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO classification_runs (
                id, project_id, author_identity_id, input_fingerprint, rules_version,
                article_coverage, original_thread_parse_ids_json, article_parse_ids_json,
                selected_match_run_ids_json, active_decisions_fingerprint, status,
                summary_json, created_at
            ) VALUES (1, ?, ?, 'classification-fingerprint-1',
                'i4a-author-classification-2', 'partial', '[1]', '[]', '[]',
                'decisions-fingerprint', 'partial', '{}', ?)""",
            (workspace.project.id, identity.id, _NOW),
        )
        post_ids = tuple(1000 + ordinal for ordinal in range(1, count + 1))
        for ordinal, classification_post_id in enumerate(post_ids, start=1):
            actor = (
                "unknown" if ordinal == 2 else "other_author" if ordinal == 4 else "target_author"
            )
            listing = "listed" if ordinal == 3 else "not_listed"
            work = "target" if ordinal == 3 else "unknown"
            connection.execute(
                """INSERT INTO post_classifications (
                    id, classification_run_id, subject_key, post_id, selected_observation_id,
                    actor_status, actor_origin, actor_reason, listing_status, listing_origin,
                    listing_reason, work_belonging, work_origin, work_reason, post_kind,
                    post_kind_origin, kind_reason, acceptance, acceptance_origin,
                    acceptance_reason, hold_reason, evidence_json
                ) VALUES (?, 1, ?, ?, ?, ?, 'deterministic', 'fixture actor', ?,
                    'deterministic', 'fixture listing', ?, 'deterministic', 'fixture work',
                    'unknown', 'default', 'not semantically classified', 'pending',
                    'default', 'not accepted', NULL, ?)""",
                (
                    classification_post_id,
                    f"post:{100 + ordinal}",
                    100 + ordinal,
                    ordinal,
                    actor,
                    listing,
                    work,
                    json.dumps({"selected_observation_id": ordinal}, separators=(",", ":")),
                ),
            )
            connection.execute(
                """INSERT INTO classification_post_observations (
                    classification_post_id, post_observation_id, role, selection_reason
                ) VALUES (?, ?, 'selected', 'fixture representative')""",
                (classification_post_id, ordinal),
            )
        connection.execute(
            """INSERT INTO classification_runs (
                id, project_id, author_identity_id, input_fingerprint, rules_version,
                article_coverage, original_thread_parse_ids_json, article_parse_ids_json,
                selected_match_run_ids_json, active_decisions_fingerprint, status,
                summary_json, created_at
            ) VALUES (2, ?, ?, 'classification-fingerprint-2',
                'i4a-author-classification-2', 'partial', '[1]', '[]', '[]',
                'decisions-fingerprint-2', 'partial', '{}', ?)""",
            (workspace.project.id, identity.id, _NOW),
        )
        connection.execute(
            """INSERT INTO post_classifications (
                id, classification_run_id, subject_key, post_id, selected_observation_id,
                actor_status, actor_origin, actor_reason, listing_status, listing_origin,
                listing_reason, work_belonging, work_origin, work_reason, post_kind,
                post_kind_origin, kind_reason, acceptance, acceptance_origin,
                acceptance_reason, hold_reason, evidence_json
            ) VALUES (2001, 2, 'post:foreign-run', 101, 1, 'target_author', 'deterministic',
                'fixture actor', 'unknown', 'deterministic', 'fixture listing', 'unknown',
                'deterministic', 'fixture work', 'unknown', 'default', 'fixture kind',
                'pending', 'default', 'fixture acceptance', NULL, '{}')"""
        )
        connection.execute(
            """INSERT INTO classification_post_observations (
                classification_post_id, post_observation_id, role, selection_reason
            ) VALUES (2001, 1, 'selected', 'fixture representative')"""
        )
        connection.commit()
    return workspace, 1, post_ids


def _semantic_service(
    root: Path, count: int = 9
) -> tuple[SemanticClassificationService, int, tuple[int, ...], Workspace]:
    workspace, run_id, post_ids = _fixture(root, count)
    return SemanticClassificationService(workspace), run_id, post_ids, workspace


def _valid_result(task: Any, *, work: str = "target", kind: str = "main") -> dict[str, object]:
    target = next(item for item in task.context if item.relation == "target")
    return {
        "task_id": task.id,
        "task_fingerprint": task.task_fingerprint,
        "work_belonging": work,
        "work_reason": "fixture work reason",
        "post_kind": kind,
        "kind_reason": "fixture kind reason",
        "evidence_refs": [
            {
                "parse_id": target.parse_id,
                "ordinal": target.ordinal,
                "post_observation_id": target.post_observation_id,
            }
        ],
        "actor_label": "fixture-agent",
        "agent_profile": task.agent_profile,
    }


def test_semantic_tasks_reuse_fingerprint_and_follow_ordinal_context(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace")
    first = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
    )[0]
    repeated = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
    )[0]
    assert repeated.id == first.id
    assert repeated.reused is True
    assert repeated.has_result is False

    task = service.get_tasks(run_id, (first.id,))[0]
    assert [item.ordinal for item in task.context] == [1, 2, 3, 4, 5]
    assert [item.relation for item in task.context] == [
        "before",
        "before",
        "target",
        "after",
        "after",
    ]
    assert task.context[2].body == " AA 3\n  fixture body  "
    assert task.context[-1].body_state == "empty"
    assert task.input["project_title"] == "架空I4-B semantic fixture"
    baseline = task.input["classification_post"]
    assert isinstance(baseline, dict)
    assert baseline["actor_status"] == "target_author"
    assert baseline["listing_reference_count"] == 0
    assert baseline["confirmed_listing_count"] == 0

    changed_window = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
        context_window=1,
    )[0]
    changed_profile = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
        agent_profile="fictional-profile-v2",
    )[0]
    assert len({first.id, changed_window.id, changed_profile.id}) == 3


def test_task_context_boundary_and_explicit_non_target_selection(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace")
    task = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[1], post_ids[3]),
        context_window=2,
    )
    reader = service.get_tasks(run_id, (task[0].id,))[0]
    reader_post = reader.input["classification_post"]
    assert isinstance(reader_post, dict)
    assert reader_post["actor_status"] == "unknown"
    assert [item.ordinal for item in reader.context] == [1, 2, 3, 4]
    context_window = reader.input["context_window"]
    assert isinstance(context_window, dict)
    assert context_window["before_boundary"] is True
    assert context_window["before_missing_count"] == 1

    other_author = service.get_tasks(run_id, (task[1].id,))[0]
    other_post = other_author.input["classification_post"]
    assert isinstance(other_post, dict)
    assert other_post["actor_status"] == "other_author"
    no_context = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
        context_window=0,
    )[0]
    assert len(service.get_tasks(run_id, (no_context.id,))[0].context) == 1


def test_maximum_semantic_context_window_uses_ordinal_neighbors(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace", count=15)
    task = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[7],),
        context_window=5,
    )[0]
    detail = service.get_tasks(run_id, (task.id,))[0]
    assert [post.ordinal for post in detail.context] == list(range(3, 14))
    assert [post.relation for post in detail.context] == [
        "before",
        "before",
        "before",
        "before",
        "before",
        "target",
        "after",
        "after",
        "after",
        "after",
        "after",
    ]


def test_task_creation_rejects_duplicates_wrong_run_and_invalid_window(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace")
    with pytest.raises(InputValidationError, match="unique"):
        service.create_tasks(
            classification_run_id=run_id,
            classification_post_ids=(post_ids[0], post_ids[0]),
        )
    with pytest.raises(InputValidationError, match="run"):
        service.create_tasks(classification_run_id=2, classification_post_ids=(post_ids[0],))
    with pytest.raises(InputValidationError, match="context_window"):
        service.create_tasks(
            classification_run_id=run_id,
            classification_post_ids=(post_ids[0],),
            context_window=6,
        )


def test_task_creation_batch_is_atomic_for_invalid_post_id(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace")
    with pytest.raises(InputValidationError, match="was not found"):
        service.create_tasks(
            classification_run_id=run_id,
            classification_post_ids=(post_ids[0], 999_999),
        )
    assert service.list_tasks(run_id, limit=10).total == 0


def test_task_creation_requires_selected_representative_and_valid_run(
    tmp_path: Path,
) -> None:
    service, run_id, post_ids, workspace = _semantic_service(tmp_path / "workspace")
    with pytest.raises(InputValidationError, match="classification run"):
        service.list_tasks(999, limit=10)
    with pytest.raises(InputValidationError, match="classification run"):
        service.list_results(999, limit=10)

    with connect_database(workspace.db_path) as connection:
        connection.execute(
            "DELETE FROM classification_post_observations WHERE classification_post_id = ?",
            (post_ids[0],),
        )
        connection.commit()
    with pytest.raises(InputValidationError, match="not selected"):
        service.create_tasks(classification_run_id=run_id, classification_post_ids=(post_ids[0],))


def test_semantic_results_preserve_independent_axes_and_unknown_submission(tmp_path: Path) -> None:
    service, run_id, post_ids, workspace = _semantic_service(tmp_path / "workspace")
    tasks = service.create_tasks(classification_run_id=run_id, classification_post_ids=post_ids)
    works = (
        "target",
        "other_work",
        "unrelated",
        "unknown",
        "target",
        "target",
        "target",
        "target",
        "unknown",
    )
    task_details = tuple(service.get_tasks(run_id, (task.id,))[0] for task in tasks)
    results = tuple(
        _valid_result(task, work=works[index], kind=_KIND[index])
        for index, task in enumerate(task_details)
    )
    before = _i4a_snapshot(workspace)
    receipts = service.submit_results(classification_run_id=run_id, results=results)
    after = _i4a_snapshot(workspace)
    assert len(receipts) == len(tasks)
    assert len({item.id for item in receipts}) == len(tasks)
    assert after == before

    saved = service.list_results(classification_run_id=run_id, limit=50, offset=0)
    assert saved.total == len(tasks)
    assert {item.work_belonging for item in saved.items} == set(_WORK)
    assert {item.post_kind for item in saved.items} == set(_KIND)
    tasks_unknown = service.list_tasks(
        run_id,
        result_status="submitted",
        work_belonging="unknown",
        post_kind="unknown",
        limit=50,
    )
    assert tasks_unknown.total == 1
    assert tasks_unknown.items[0].result_status == "submitted"
    assert tasks_unknown.items[0].result_work_belonging == "unknown"
    pending = service.list_tasks(run_id, result_status="pending", limit=50)
    assert pending.total == 0


def test_result_replay_is_idempotent_and_conflict_cannot_overwrite(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace")
    task = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[0],),
    )[0]
    result = _valid_result(service.get_tasks(run_id, (task.id,))[0])
    first = service.submit_results(classification_run_id=run_id, results=(result,))[0]
    repeated = service.submit_results(classification_run_id=run_id, results=(result,))[0]
    assert repeated.id == first.id
    assert repeated.reused is True

    changed = dict(result)
    changed["work_belonging"] = "other_work"
    with pytest.raises(InputValidationError, match="immutable"):
        service.submit_results(classification_run_id=run_id, results=(changed,))
    page = service.list_results(classification_run_id=run_id, limit=10)
    assert page.total == 1
    assert page.items[0].work_belonging == "target"


@pytest.mark.parametrize(
    ("change", "message"),
    (
        ("unknown_key", "unsupported result field"),
        ("invalid_enum", "unsupported work_belonging"),
        ("wrong_fingerprint", "task fingerprint"),
        ("out_of_scope_evidence", "evidence reference"),
        ("profile_mismatch", "agent_profile"),
        ("long_reason", "work_reason"),
    ),
)
def test_invalid_semantic_results_are_rejected(tmp_path: Path, change: str, message: str) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / change)
    task_ref = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[0],),
    )[0]
    task = service.get_tasks(run_id, (task_ref.id,))[0]
    result = _valid_result(task)
    if change == "unknown_key":
        result["acceptance"] = "included"
    elif change == "invalid_enum":
        result["work_belonging"] = "maybe"
    elif change == "wrong_fingerprint":
        result["task_fingerprint"] = "0" * 64
    elif change == "out_of_scope_evidence":
        result["evidence_refs"] = [{"parse_id": 1, "ordinal": 99, "post_observation_id": 99}]
    elif change == "profile_mismatch":
        result["agent_profile"] = "different-profile"
    elif change == "long_reason":
        result["work_reason"] = "x" * 1001
    with pytest.raises(InputValidationError, match=message):
        service.submit_results(classification_run_id=run_id, results=(result,))
    assert service.list_results(classification_run_id=run_id, limit=10).total == 0


def test_result_batch_validation_is_atomic_across_tasks_and_run_scope(tmp_path: Path) -> None:
    service, run_id, post_ids, _workspace = _semantic_service(tmp_path / "workspace")
    first, second = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[0], post_ids[1]),
    )
    first_result = _valid_result(service.get_tasks(run_id, (first.id,))[0])
    invalid_result = _valid_result(service.get_tasks(run_id, (second.id,))[0])
    invalid_result["task_fingerprint"] = "f" * 64
    with pytest.raises(InputValidationError, match="task fingerprint"):
        service.submit_results(
            classification_run_id=run_id,
            results=(first_result, invalid_result),
        )
    assert service.list_results(classification_run_id=run_id, limit=10).total == 0

    foreign_run_task = service.create_tasks(
        classification_run_id=2,
        classification_post_ids=(2001,),
    )[0]
    with pytest.raises(InputValidationError, match="classification run"):
        service.get_tasks(run_id, (foreign_run_task.id,))
    foreign_result = _valid_result(service.get_tasks(2, (foreign_run_task.id,))[0])
    with pytest.raises(InputValidationError, match="classification run"):
        service.submit_results(classification_run_id=run_id, results=(foreign_result,))


def test_result_schema_and_stored_task_are_database_immutable(tmp_path: Path) -> None:
    service, run_id, post_ids, workspace = _semantic_service(tmp_path / "workspace")
    task = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[0],),
    )[0]
    result = _valid_result(service.get_tasks(run_id, (task.id,))[0])
    saved = service.submit_results(classification_run_id=run_id, results=(result,))[0]
    with connect_database(workspace.db_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE semantic_tasks SET agent_profile='changed' WHERE id=?", (task.id,)
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("DELETE FROM semantic_results WHERE id=?", (saved.id,))
        connection.rollback()


def test_task_source_digest_change_creates_new_task_and_hides_old_body(tmp_path: Path) -> None:
    service, run_id, post_ids, workspace = _semantic_service(tmp_path / "workspace")
    old = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
    )[0]
    with connect_database(workspace.db_path) as connection:
        connection.execute("UPDATE post_observations SET body='changed fixture' WHERE id=3")
        connection.commit()
    new = service.create_tasks(
        classification_run_id=run_id,
        classification_post_ids=(post_ids[2],),
    )[0]
    assert old.task_fingerprint != new.task_fingerprint
    with pytest.raises(InputValidationError, match="source digest"):
        service.get_tasks(run_id, (old.id,))
    assert service.get_tasks(run_id, (new.id,))[0].context[2].body == "changed fixture"


def test_semantic_task_detail_response_pages_by_actual_utf8_bytes() -> None:
    body = "界" * 1_000
    encoded = body.encode("utf-8")
    contexts = tuple(
        SemanticContextPost(
            position=index,
            relation="target" if index == 5 else "before" if index < 5 else "after",
            parse_id=7,
            post_observation_id=100 + index,
            ordinal=index + 1,
            original_number=900 + index,
            body_state="present",
            body_sha256=hashlib.sha256(encoded).hexdigest(),
            body_utf8_bytes=len(encoded),
            body_char_count=len(body),
            metadata={"trip": "fictional-trip", "uid": f"fixture-{index}"},
            body=body,
        )
        for index in range(11)
    )
    detail = SemanticTaskDetail(
        id=1,
        classification_run_id=1,
        classification_post_id=1,
        task_fingerprint="a" * 64,
        agent_profile="external-agent-v1",
        rubric_version="i4b-semantic-classification-1",
        task_contract_version="i4b-semantic-task-1",
        context_window=5,
        input={"large_i4a_evidence": "根拠" * 8_000},
        context=contexts,
        has_result=False,
        result_id=None,
        created_at="2026-12-04T00:00:00+00:00",
    )

    serialized = _semantic_task_page(
        (detail,),
        total=1,
        project_id="fixture-project",
        limit=1,
        offset=0,
        body_offset=0,
        body_chars=1_000,
    )
    payload = json.loads(serialized)
    assert len(serialized.encode("utf-8")) <= 60 * 1024
    assert payload["returned"] == 1
    assert 0 < payload["body_chars_per_context"] < 1_000
    target = payload["items"][0]["context"][5]
    assert target["body"] == body[: payload["body_chars_per_context"]]
    assert target["body_chunk"]["next_offset"] == len(target["body"])
    assert target["parsed_get_reference"]["parse_id"] == 7
    assert target["parsed_get_reference"]["offset"] == target["ordinal"] - 1
    assert target["next_parsed_get_reference"]["body_offset"] == len(target["body"])


def test_semantic_result_pages_shrink_to_utf8_response_limit() -> None:
    refs = tuple(
        {"parse_id": 1, "ordinal": index + 1, "post_observation_id": index + 1}
        for index in range(20)
    )
    results = tuple(
        SemanticResult(
            id=index + 1,
            task_id=index + 1,
            classification_run_id=1,
            classification_post_id=index + 1,
            task_fingerprint=f"{index + 1:064x}",
            result_fingerprint=f"{index + 100:064x}",
            work_belonging="target",
            work_reason="根拠" * 500,
            post_kind="main",
            kind_reason="投稿本文の役割を示す理由。" * 100,
            evidence_refs=refs,
            confidence="medium",
            hold_reason=None,
            actor_label="fixture-agent",
            agent_profile="external-agent-v1",
            provider=None,
            model=None,
            rubric_version="i4b-semantic-classification-1",
            created_at="2026-12-04T00:00:00+00:00",
        )
        for index in range(50)
    )
    serialized = _render_bounded_page(50, 50, 0, results)
    payload = json.loads(serialized)
    assert len(serialized.encode("utf-8")) <= 60 * 1024
    assert 1 <= payload["returned"] < 50
    assert payload["next_offset"] == payload["returned"]
    assert len(payload["items"][0]["work_reason"]) == 1_000


def _i4a_snapshot(workspace: Workspace) -> dict[str, list[tuple[object, ...]]]:
    tables = (
        "author_identities",
        "author_identity_aliases",
        "classification_runs",
        "classification_run_articles",
        "post_classifications",
        "classification_post_observations",
        "classification_listed_items",
        "classification_listed_candidates",
        "fetch_records",
        "parse_records",
        "post_observations",
        "raw_artifacts",
    )
    with connect_database(workspace.db_path) as connection:
        return {
            table: [
                tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in tables
        }
