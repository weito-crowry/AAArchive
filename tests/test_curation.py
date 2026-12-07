import hashlib
import json
import sqlite3
from pathlib import Path
from typing import cast

import pytest

from aaarchive import cli
from aaarchive.curation.models import CurationItem
from aaarchive.curation.service import CurationService
from aaarchive.database import connect_database
from aaarchive.errors import InputValidationError
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_NOW = "2026-12-05T00:00:00+00:00"


def _fixture(root: Path) -> Workspace:
    workspace = Workspace.init(root, "fictional I5-A fixture")
    artifact = RawStore(root).store(b"<html>fictional fixture only</html>")
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        for parse_id, kind, url, title in (
            (1, "thread", "https://fixture.test/thread/1", "fictional thread"),
            (2, "aggregator_article", "https://fixture.test/article/1", "fictional article 1"),
            (3, "aggregator_article", "https://fixture.test/article/2", "fictional article 2"),
        ):
            connection.execute(
                """INSERT INTO fetch_records (
                    id, project_id, source_kind, requested_url, final_url, started_at,
                    finished_at, http_status, content_type, charset_hint, artifact_sha256,
                    status
                ) VALUES (?, ?, 'http', ?, ?, ?, ?, 200, 'text/html', 'utf-8', ?, 'succeeded')""",
                (parse_id, workspace.project.id, url, url, _NOW, _NOW, artifact.sha256),
            )
            connection.execute(
                """INSERT INTO parse_records (
                    id, fetch_id, artifact_sha256, requested_url, final_url, adapter_id,
                    adapter_revision, page_kind, title, encoding, encoding_source,
                    input_fingerprint, status, record_count, created_at
                ) VALUES (?, ?, ?, ?, ?, 'fictional', '1', ?, ?, 'utf-8', 'http_charset',
                    ?, 'succeeded', 2, ?)""",
                (
                    parse_id,
                    parse_id,
                    artifact.sha256,
                    url,
                    url,
                    kind,
                    title,
                    f"parse-fingerprint-{parse_id}",
                    _NOW,
                ),
            )
        connection.execute(
            "INSERT INTO boards VALUES (1, 'fixture', 'board', 'https://fixture.test')"
        )
        connection.execute(
            "INSERT INTO threads VALUES (1, 1, 'thread-1', 'fictional thread', 'https://fixture.test/thread/1')"
        )
        connection.execute(
            "INSERT INTO thread_observations VALUES "
            "(1, 1, 1, 'fictional thread', 'https://fixture.test/thread/1', "
            "'thread-1', '{}')"
        )
        connection.executemany("INSERT INTO posts VALUES (?, 1, ?)", ((10, 1), (11, 2), (12, 3)))
        for observation_id, post_id, ordinal, body in (
            (1, 10, 1, "導入 α\n  AA  "),
            (2, 11, 2, "other author"),
            (3, 12, 3, "unlisted candidate"),
        ):
            connection.execute(
                """INSERT INTO post_observations (
                    id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, datetime_raw, uid, body, locator, deleted, body_state
                ) VALUES (?, 1, ?, ?, ?, ?, 'fictional header', 'Fictional', 'trip-fixture',
                    '2026/12/05', ?, ?, ?, 0, 'present')""",
                (
                    observation_id,
                    post_id,
                    ordinal,
                    ordinal,
                    str(ordinal),
                    f"uid-{ordinal}",
                    body,
                    f"a:{ordinal}",
                ),
            )
        for article_id, parse_id, title, url in (
            (1, 2, "fictional article 1", "https://fixture.test/article/1"),
            (2, 3, "fictional article 2", "https://fixture.test/article/2"),
        ):
            connection.execute(
                "INSERT INTO aggregate_articles VALUES (?, 'fixture', ?, ?)",
                (article_id, str(article_id), url),
            )
            connection.execute(
                "INSERT INTO article_observations VALUES (?, ?, ?, ?, NULL, NULL, '{}')",
                (article_id, parse_id, article_id, title),
            )
        listed: tuple[tuple[int, int, int, int, int, str], ...] = (
            (101, 2, 1, 1, 1, "listed one"),
            (102, 2, 1, 2, 2, "held listing"),
            (103, 3, 2, 1, 2, "other author listing"),
        )
        for listed_id, parse_id, article_id, ordinal, number, body in listed:
            connection.execute(
                """INSERT INTO listed_posts (
                    id, parse_id, article_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, datetime_raw, uid, body, locator, body_state
                ) VALUES (?, ?, ?, ?, ?, ?, 'listed header', 'Fictional', 'trip-fixture',
                    '2026/12/05', ?, ?, ?, 'present')""",
                (
                    listed_id,
                    parse_id,
                    article_id,
                    ordinal,
                    number,
                    str(number),
                    f"uid-{number}",
                    body,
                    f"dt:{ordinal}",
                ),
            )
        connection.executemany(
            """INSERT INTO match_runs VALUES (
                 ?, ?, ?, '[1]', 'i3-match-3', ?, 'succeeded', '{}', ?
            )""",
            (
                (11, workspace.project.id, 2, "match-fingerprint-11", _NOW),
                (12, workspace.project.id, 3, "match-fingerprint-12", _NOW),
            ),
        )
        connection.executemany(
            """INSERT INTO match_candidates (
                id, match_run_id, listed_post_id, post_observation_id, mechanical_status,
                evidence_json, created_at
            ) VALUES (?, ?, ?, ?, ?, '{}', ?)""",
            (
                (21, 11, 101, 1, "matched", _NOW),
                (22, 11, 102, 2, "conflict", _NOW),
                (23, 12, 103, 2, "matched", _NOW),
            ),
        )
        connection.execute(
            """INSERT INTO author_identities (
                id, project_id, label, configured_by, evidence, config_fingerprint, created_at
            ) VALUES (1, ?, 'fictional author', 'user', 'fixture', 'author-fp', ?)""",
            (workspace.project.id, _NOW),
        )
        connection.execute(
            """INSERT INTO classification_runs (
                id, project_id, author_identity_id, input_fingerprint, rules_version,
                article_coverage, original_thread_parse_ids_json, article_parse_ids_json,
                selected_match_run_ids_json, active_decisions_fingerprint, status,
                summary_json, created_at
            ) VALUES (1, ?, 1, 'classification-fp', 'i4a-author-classification-2',
                'complete', '[1]', '[2,3]', '[11,12]', 'decisions-fp', 'partial',
                '{"article_coverage":"complete"}', ?)""",
            (workspace.project.id, _NOW),
        )
        connection.executemany(
            "INSERT INTO classification_run_articles VALUES (?, 1, ?, ?, ?, ?)",
            (
                (1, 2, 11, "match-fingerprint-11", "decisions-11"),
                (2, 3, 12, "match-fingerprint-12", "decisions-12"),
            ),
        )
        _classification_post(connection, 201, 10, 1, "target_author", "listed")
        _classification_post(connection, 202, 11, 2, "other_author", "listed")
        _classification_post(connection, 203, 12, 3, "target_author", "not_listed")
        classification_listed: tuple[
            tuple[
                int, int, int, int, int, int | None, int | None, int | None, int | None, str, str
            ],
            ...,
        ] = (
            (301, 2, 101, 1, 11, 21, 201, 10, 1, "linked", "selected_match"),
            (302, 2, 102, 2, 11, None, None, None, None, "held", "ambiguous"),
            (303, 3, 103, 1, 12, 23, 202, 11, 2, "linked", "selected_match"),
        )
        for (
            item_id,
            article_parse,
            listed_id,
            ordinal,
            match_run,
            candidate_id,
            class_post_id,
            original_post_id,
            post_observation_id,
            status,
            reason,
        ) in classification_listed:
            connection.execute(
                """INSERT INTO classification_listed_items (
                    id, classification_run_id, article_parse_id, listed_post_id, listed_ordinal,
                    match_run_id, match_candidate_id, classification_post_id, original_post_id,
                    original_post_observation_id, resolution_status, reason_code,
                    candidate_ids_json, evidence_json, created_at
                ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', '{}', ?)""",
                (
                    item_id,
                    article_parse,
                    listed_id,
                    ordinal,
                    match_run,
                    candidate_id,
                    class_post_id,
                    original_post_id,
                    post_observation_id,
                    status,
                    reason,
                    _NOW,
                ),
            )
        for item_id, match_candidate_id, class_post, post_id, obs_id, status, role in (
            (301, 21, 201, 10, 1, "matched", "selected"),
            (302, 22, None, 11, 2, "conflict", "alternative"),
            (303, 23, 202, 11, 2, "matched", "selected"),
        ):
            connection.execute(
                """INSERT INTO classification_listed_candidates VALUES (
                    ?, ?, ?, ?, ?, ?, ?, NULL, 0
                )""",
                (item_id, match_candidate_id, class_post, post_id, obs_id, status, role),
            )
        for task_id, result_id, post_class_id, work, kind in (
            (1, 1, 201, "target", "unknown"),
            (2, 2, 203, "unknown", "unknown"),
        ):
            task_fingerprint = hashlib.sha256(f"task-{task_id}".encode()).hexdigest()
            result_fingerprint = hashlib.sha256(f"result-{result_id}".encode()).hexdigest()
            connection.execute(
                """INSERT INTO semantic_tasks (
                    id, classification_run_id, classification_post_id, task_fingerprint,
                    agent_profile, rubric_version, task_contract_version, context_window,
                    input_json, created_at
                ) VALUES (?, 1, ?, ?, 'fictional-agent', 'i4b-rubric-1', 'task-v1', 0, '{}', ?)""",
                (task_id, post_class_id, task_fingerprint, _NOW),
            )
            connection.execute(
                """INSERT INTO semantic_results (
                    id, semantic_task_id, task_fingerprint, result_fingerprint,
                    work_belonging, work_reason, post_kind, kind_reason, evidence_refs_json,
                    actor_label, agent_profile, rubric_version, created_at
                ) VALUES (?, ?, ?, ?, ?, 'fixture', ?, 'fixture', '[]', 'fictional',
                    'fictional-agent', 'i4b-rubric-1', ?)""",
                (result_id, task_id, task_fingerprint, result_fingerprint, work, kind, _NOW),
            )
        connection.commit()
    return workspace


def _classification_post(
    connection: sqlite3.Connection,
    class_post_id: int,
    post_id: int,
    observation_id: int,
    actor: str,
    listing: str,
) -> None:
    connection.execute(
        """INSERT INTO post_classifications (
            id, classification_run_id, subject_key, post_id, selected_observation_id,
            actor_status, actor_origin, actor_reason, listing_status, listing_origin,
            listing_reason, work_belonging, work_origin, work_reason, post_kind,
            post_kind_origin, kind_reason, acceptance, acceptance_origin, acceptance_reason,
            evidence_json
        ) VALUES (?, 1, ?, ?, ?, ?, 'deterministic', 'fixture', ?, 'deterministic',
            'fixture', 'unknown', 'deterministic', 'fixture', 'unknown', 'default', 'fixture',
            'pending', 'default', 'fixture', '{}')""",
        (class_post_id, f"post:{post_id}", post_id, observation_id, actor, listing),
    )
    connection.execute(
        "INSERT INTO classification_post_observations VALUES (?, ?, 'selected', 'fixture')",
        (class_post_id, observation_id),
    )


def _add_semantic_result(
    workspace: Workspace,
    *,
    task_id: int,
    result_id: int,
    classification_post_id: int,
    work_belonging: str,
    post_kind: str,
) -> None:
    task_fingerprint = hashlib.sha256(f"task-{task_id}".encode()).hexdigest()
    result_fingerprint = hashlib.sha256(f"result-{result_id}".encode()).hexdigest()
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO semantic_tasks (
                id, classification_run_id, classification_post_id, task_fingerprint,
                agent_profile, rubric_version, task_contract_version, context_window,
                input_json, created_at
            ) VALUES (?, 1, ?, ?, 'fictional-agent', 'i4b-rubric-1', 'task-v1', 0, '{}', ?)""",
            (task_id, classification_post_id, task_fingerprint, _NOW),
        )
        connection.execute(
            """INSERT INTO semantic_results (
                id, semantic_task_id, task_fingerprint, result_fingerprint,
                work_belonging, work_reason, post_kind, kind_reason, evidence_refs_json,
                actor_label, agent_profile, rubric_version, created_at
            ) VALUES (?, ?, ?, ?, ?, 'fixture', ?, 'fixture', '[]', 'fictional',
                'fictional-agent', 'i4b-rubric-1', ?)""",
            (
                result_id,
                task_id,
                task_fingerprint,
                result_fingerprint,
                work_belonging,
                post_kind,
                _NOW,
            ),
        )
        connection.commit()


def _order() -> list[dict[str, object]]:
    return [
        {
            "parse_id": 2,
            "order_state": "provisional",
            "order_source": "agent",
            "evidence": "fictional sequence",
        },
        {
            "parse_id": 3,
            "order_state": "unknown",
            "order_source": "unknown",
            "evidence": "no ordering evidence",
        },
    ]


def test_create_reuses_explicit_snapshot_and_keeps_pending_diagnostics(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            "UPDATE match_candidates SET evidence_json=? WHERE id=21",
            ('{"number_match":true}',),
        )
        connection.execute(
            "UPDATE match_candidates SET evidence_json=? WHERE id=22",
            ('{"conflicts":["trip"]}',),
        )
        connection.commit()
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1,
        semantic_result_ids=(1, 2),
        article_order=_order(),
        actor_label="fictional-agent",
    )
    reused = service.create(
        classification_run_id=1,
        semantic_result_ids=(1, 2),
        article_order=_order(),
        actor_label="fictional-agent",
    )

    assert reused.id == created.id and reused.reused
    assert created.source_status == "partial"
    assert created.summary["listed_occurrence_count"] == 3
    assert created.summary["unassigned_target_author_count"] == 1
    episodes = service.episodes(created.id, limit=10)
    assert [episode.order_state for episode in episodes.items] == ["provisional", "unknown"]
    first_episode = service.repository.list_items(
        created.id, limit=10, offset=0, episode_id=episodes.items[0].id
    ).items
    listed_items = {
        item.listed_post_id: item for item in first_episode if item.listed_post_id is not None
    }
    assert listed_items[101].reason_code == "selected_match"
    assert listed_items[101].match_evidence == {"number_match": True}
    assert listed_items[101].candidate_evidence[0]["candidate_role"] == "selected"
    assert listed_items[102].reason_code == "ambiguous"
    assert listed_items[102].candidate_evidence[0]["candidate_role"] == "alternative"
    assert listed_items[102].candidate_evidence[0]["evidence"] == {"conflicts": ["trip"]}
    with connect_database(workspace.db_path) as connection:
        items = connection.execute(
            "SELECT acceptance, role, section FROM curation_items "
            "WHERE curation_run_id=? ORDER BY id",
            (created.id,),
        ).fetchall()
        old_classification = connection.execute(
            "SELECT input_fingerprint FROM classification_runs WHERE id=1"
        ).fetchone()[0]
    assert [tuple(row) for row in items] == [
        ("pending", "candidate", "main"),
        ("pending", "other", "none"),
        ("pending", "other", "none"),
        ("pending", "unassigned", "none"),
    ]
    assert old_classification == "classification-fp"
    assert service.candidates(created.id).total == 1


def test_multiple_matched_listing_candidates_are_held(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "ambiguous-listing")
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO match_candidates (
                id, match_run_id, listed_post_id, post_observation_id, mechanical_status,
                evidence_json, created_at
            ) VALUES (24, 11, 101, 3, 'matched', '{}', ?)""",
            (_NOW,),
        )
        connection.execute(
            """INSERT INTO classification_listed_candidates VALUES (
                301, 24, 203, 12, 3, 'matched', 'alternative', NULL, 0
            )"""
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM classification_listed_candidates "
                "WHERE classification_listed_item_id=301 AND mechanical_status='matched'"
            ).fetchone()[0]
            == 2
        )
        connection.commit()

    created = CurationService(workspace).create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )

    with connect_database(workspace.db_path) as connection:
        selected_item = connection.execute(
            "SELECT eligibility, acceptance FROM curation_items "
            "WHERE curation_run_id=? AND listed_post_id=101",
            (created.id,),
        ).fetchone()
    assert tuple(selected_item) == ("held", "pending")


def test_contradictory_semantic_results_hold_listing_without_selecting_one(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "semantic-conflict")
    _add_semantic_result(
        workspace,
        task_id=3,
        result_id=3,
        classification_post_id=201,
        work_belonging="other_work",
        post_kind="main",
    )
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1,
        semantic_result_ids=(1, 2, 3),
        article_order=_order(),
    )
    item = next(
        item
        for item in service.repository.list_items(created.id, limit=10, offset=0).items
        if item.listed_post_id == 101
    )
    assert item.eligibility == "held"
    assert item.reason_code == "selected_match"
    assert item.reason == "conflicting_semantic_results"
    assert item.semantic_work_belonging == "conflict"
    assert item.semantic_result_ids == (1, 3)


def test_cross_episode_duplicate_requires_explicit_reference(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "cross-episode")
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO listed_posts (
                id, parse_id, article_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, datetime_raw, uid, body, locator, body_state
            ) VALUES (104, 3, 2, 2, 1, '1', 'listed header', 'Fictional', 'trip-fixture',
                '2026/12/05', 'uid-1', 'repeated post', 'dt:2', 'present')"""
        )
        connection.execute(
            """INSERT INTO match_candidates (
                id, match_run_id, listed_post_id, post_observation_id, mechanical_status,
                evidence_json, created_at
            ) VALUES (24, 12, 104, 1, 'matched', '{"number_match":true}', ?)""",
            (_NOW,),
        )
        connection.execute(
            """INSERT INTO classification_listed_items (
                id, classification_run_id, article_parse_id, listed_post_id, listed_ordinal,
                match_run_id, match_candidate_id, classification_post_id, original_post_id,
                original_post_observation_id, resolution_status, reason_code,
                candidate_ids_json, evidence_json, created_at
            ) VALUES (304, 1, 3, 104, 2, 12, 24, 201, 10, 1, 'linked', 'selected_match',
                '[24]', '{}', ?)""",
            (_NOW,),
        )
        connection.execute(
            """INSERT INTO classification_listed_candidates VALUES (
                304, 24, 201, 10, 1, 'matched', 'selected', NULL, 0
            )"""
        )
        connection.commit()

    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        article_items = connection.execute(
            "SELECT id, article_parse_id FROM curation_items "
            "WHERE curation_run_id=? AND original_post_id=10 ORDER BY id",
            (created.id,),
        ).fetchall()
    by_article = {int(row["article_parse_id"]): int(row["id"]) for row in article_items}
    assert set(by_article) == {2, 3}
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "article_candidates_update",
                "article_parse_id": 2,
                "acceptance": "included",
                "role": "main",
                "section": "main",
                "reason": "fictional first occurrence review",
            },
        ),
    )
    with pytest.raises(InputValidationError, match="cross-episode reuse"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "article_candidates_update",
                    "article_parse_id": 3,
                    "acceptance": "included",
                    "role": "main",
                    "section": "main",
                    "reason": "fictional duplicate review",
                },
            ),
        )
    assert service.get(created.id).current_revision == 1

    create_episode = service.apply(
        curation_run_id=created.id,
        expected_revision=1,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "episode_create",
                "title": "fictional reference episode",
                "order_state": "unknown",
                "order_source": "unknown",
                "evidence": "explicit fixture reference test",
            },
        ),
    )
    with connect_database(workspace.db_path) as connection:
        reference_episode_id = int(
            connection.execute(
                "SELECT id FROM curation_episodes WHERE curation_run_id=? AND created_revision=?",
                (created.id, create_episode.revision),
            ).fetchone()[0]
        )
    service.apply(
        curation_run_id=created.id,
        expected_revision=2,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "items_move",
                "item_ids": [by_article[3]],
                "episode_id": reference_episode_id,
                "section": "main",
                "role": "reference",
                "acceptance": "included",
                "reference_reason": "fictional explicit cross-episode reference",
            },
        ),
    )
    reference = service.repository.list_items(
        created.id, limit=10, offset=0, episode_id=reference_episode_id
    ).items[0]
    assert reference.acceptance == "included"
    assert reference.role == "reference"
    reviews = service.reviews(created.id, review_kind="relation", relation_type="intro_reference")
    assert reviews.total == 1
    assert reviews.items[0].status == "applied"


def test_author_override_item_is_visible_in_unassigned_candidates(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "override-candidate")
    with connect_database(workspace.db_path) as connection:
        connection.execute("INSERT INTO posts VALUES (13, 1, 4)")
        connection.execute(
            """INSERT INTO post_observations (
                id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, datetime_raw, uid, body, locator, deleted, body_state
            ) VALUES (4, 1, 13, 4, 4, '4', 'header', 'Fictional', 'different-trip',
                '2026/12/05', 'uid-4', 'unlisted author post', 'a:4', 0, 'present')"""
        )
        _classification_post(connection, 204, 13, 4, "other_author", "not_listed")
        connection.commit()
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    body = "unlisted author post"
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "author_override",
                "classification_post_id": 204,
                "actor_status": "target_author",
                "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                "evidence_observation_ids": [1],
                "reason": "fictional post-scoped author evidence",
            },
        ),
    )

    candidates = service.candidates(
        created.id, actor_status="target_author", listing_status="not_listed"
    )

    overlay_item = next(item for item in candidates.items if item.classification_post_id == 204)
    assert candidates.total == 2
    assert overlay_item.actor_status_i4a == "other_author"
    assert overlay_item.actor_status_effective == "target_author"
    assert overlay_item.seed_item_id is None


@pytest.mark.parametrize(
    ("work_belonging", "post_kind", "expected_eligibility"),
    (
        ("other_work", "main", "held"),
        ("target", "reader", "held"),
        ("target", "notice", "candidate"),
    ),
)
def test_semantic_work_and_kind_do_not_auto_adopt_notice_or_other_posts(
    tmp_path: Path,
    work_belonging: str,
    post_kind: str,
    expected_eligibility: str,
) -> None:
    workspace = _fixture(tmp_path / f"{work_belonging}-{post_kind}")
    _add_semantic_result(
        workspace,
        task_id=3,
        result_id=3,
        classification_post_id=201,
        work_belonging=work_belonging,
        post_kind=post_kind,
    )
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(2, 3), article_order=_order()
    )
    candidate = next(
        item
        for item in service.repository.list_items(created.id, limit=10, offset=0).items
        if item.listed_post_id == 101
    )
    assert candidate.eligibility == expected_eligibility
    assert candidate.acceptance == "pending"
    if post_kind == "notice":
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "items_update",
                    "item_ids": [candidate.id],
                    "acceptance": "excluded",
                    "role": "notice",
                    "section": "none",
                    "reason": "fictional notice reviewed as excluded",
                },
            ),
        )
        updated = next(
            item
            for item in service.repository.list_items(created.id, limit=10, offset=0).items
            if item.id == candidate.id
        )
        assert updated.acceptance == "excluded"
        assert updated.role == "notice"


def test_unlisted_insertion_and_supplement_projection_order(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "supplement")
    with connect_database(workspace.db_path) as connection:
        connection.execute("INSERT INTO posts VALUES (13, 1, 4)")
        connection.execute(
            """INSERT INTO post_observations (
                id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, datetime_raw, uid, body, locator, deleted, body_state
            ) VALUES (4, 1, 13, 4, 4, '4', 'header', 'Fictional', 'trip-fixture',
                '2026/12/05', 'uid-4', 'unknown listing candidate', 'a:4', 0, 'present')"""
        )
        _classification_post(connection, 204, 13, 4, "target_author", "unknown")
        connection.commit()
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        main_item = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? AND listed_post_id=101",
                (created.id,),
            ).fetchone()[0]
        )
        unlisted_item = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=203",
                (created.id,),
            ).fetchone()[0]
        )
        unknown_body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=4").fetchone()[0]
        )
    episode = next(
        item
        for item in service.episodes(created.id, limit=10).items
        if item.source_article_parse_id == 2
    )
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "items_move",
                "item_ids": [unlisted_item],
                "episode_id": episode.id,
                "section": "main",
                "role": "main",
            },
            {
                "type": "item_add_unlisted",
                "classification_post_id": 204,
                "episode_id": episode.id,
                "body_sha256": hashlib.sha256(unknown_body.encode("utf-8")).hexdigest(),
                "section": "supplement",
                "role": "setting",
            },
        ),
    )
    with connect_database(workspace.db_path) as connection:
        unknown_item = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=204",
                (created.id,),
            ).fetchone()[0]
        )
    service.apply(
        curation_run_id=created.id,
        expected_revision=1,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [main_item],
                "acceptance": "included",
                "role": "main",
                "section": "main",
                "reason": "fictional main text review",
            },
            {
                "type": "items_update",
                "item_ids": [unlisted_item, main_item],
                "acceptance": "included",
                "role": "main",
                "section": "main",
                "reason": "fictional main and inserted author post review",
            },
            {
                "type": "items_update",
                "item_ids": [unknown_item],
                "acceptance": "included",
                "role": "setting",
                "section": "supplement",
                "reason": "fictional supplement review",
            },
        ),
    )
    projection = service.projection(created.id, episode_id=episode.id, limit=10)
    projected = cast(list[dict[str, object]], projection["items"])
    selected = [item for item in projected if item["acceptance"] == "included"]
    assert [item["section"] for item in selected] == ["main", "main", "supplement"]
    assert {selected[0]["original_post_id"], selected[1]["original_post_id"]} == {10, 12}
    assert selected[2]["classification_post_id"] == 204


def test_episode_order_changes_require_and_return_explicit_order(tmp_path: Path) -> None:
    service = CurationService(_fixture(tmp_path / "episode-order"))
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    original = service.episodes(created.id, limit=10).items
    reversed_ids = [original[1].id, original[0].id]
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "episodes_reorder",
                "episode_ids": reversed_ids,
                "order_state": "confirmed",
                "order_source": "agent",
                "evidence": "fictional explicit sequence evidence",
            },
        ),
    )
    reordered = service.episodes(created.id, limit=10).items
    assert [item.id for item in reordered] == reversed_ids
    assert [item.episode_order for item in reordered] == [1, 2]
    assert all(item.order_state == "confirmed" for item in reordered)


def test_correction_notice_stays_pending_until_complete_replacement_is_supplied(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "pending-correction")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items WHERE curation_run_id=? "
                "AND listed_post_id IS NOT NULL",
                (created.id,),
            )
        }
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "relation_add",
                "source_item_id": items[103],
                "target_item_id": items[101],
                "relation_type": "correction",
                "status": "pending",
                "reason": "fictional correction announcement only",
                "evidence_observation_ids": [1],
            },
        ),
    )
    pending = service.reviews(created.id, relation_type="correction").items[0]
    assert pending.status == "pending"
    with pytest.raises(InputValidationError, match="replacement range"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "relation_status",
                    "relation_id": pending.id,
                    "status": "applied",
                },
            ),
        )
    projection = service.projection(created.id, body_item_id=items[101], body_chars=100)
    body_chunk = cast(dict[str, object], projection["body_chunk"])
    assert body_chunk["text"] == body
    assert service.get(created.id).current_revision == 1


def test_cli_curation_create_review_apply_and_projection_vertical_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = _fixture(tmp_path / "cli-workspace")
    create_path = tmp_path / "create.json"
    create_path.write_text(
        json.dumps(
            {
                "classification_run_id": 1,
                "semantic_result_ids": [1, 2],
                "article_order": _order(),
                "actor_label": "fictional-agent",
            }
        ),
        encoding="utf-8",
    )

    assert (
        cli.main(
            [
                "curation",
                "create",
                "--workspace",
                str(workspace.root),
                "--input-json",
                str(create_path),
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    curation_id = created["curation_run"]["id"]

    assert cli.main(["curation", "list", "--workspace", str(workspace.root), "--limit", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 1
    assert (
        cli.main(
            [
                "curation",
                "candidates",
                "--workspace",
                str(workspace.root),
                "--curation-run-id",
                str(curation_id),
                "--listing-status",
                "not_listed",
                "--work-belonging",
                "unknown",
                "--post-kind",
                "unknown",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["total"] == 1
    assert (
        cli.main(
            [
                "curation",
                "reviews",
                "--workspace",
                str(workspace.root),
                "--curation-run-id",
                str(curation_id),
                "--review-kind",
                "relation",
                "--limit",
                "1",
            ]
        )
        == 0
    )
    reviews = json.loads(capsys.readouterr().out)
    assert reviews["total"] == 0
    assert reviews["returned"] == 0

    episode_page = CurationService(workspace).episodes(curation_id, limit=10)
    episode = episode_page.items[0]
    edit_path = tmp_path / "edits.json"
    edit_path.write_text(
        json.dumps(
            {
                "curation_run_id": curation_id,
                "expected_revision": 0,
                "actor_label": "fictional-agent",
                "operations": [
                    {"type": "episode_update", "episode_id": episode.id, "title": "reviewed"}
                ],
            }
        ),
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "curation",
                "apply",
                "--workspace",
                str(workspace.root),
                "--input-json",
                str(edit_path),
            ]
        )
        == 0
    )
    revision = json.loads(capsys.readouterr().out)
    assert revision["revision"]["revision"] == 1

    assert (
        cli.main(
            [
                "curation",
                "projection",
                "--workspace",
                str(workspace.root),
                "--curation-run-id",
                str(curation_id),
                "--episode-id",
                str(episode.id),
            ]
        )
        == 0
    )
    projection = json.loads(capsys.readouterr().out)
    assert projection["items"][0]["episode_id"] == episode.id
    assert len(capsys.readouterr().err) == 0


def test_atomic_revisions_episode_merge_split_and_idempotent_replay(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        item_ids: dict[int, int] = {}
        for row in connection.execute(
            "SELECT id, article_parse_id FROM curation_items WHERE curation_run_id=? "
            "AND article_parse_id IS NOT NULL ORDER BY id",
            (created.id,),
        ):
            item_ids.setdefault(int(row["article_parse_id"]), int(row["id"]))
        episode_ids = {
            int(row["source_article_parse_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, source_article_parse_id FROM curation_episodes WHERE curation_run_id=?",
                (created.id,),
            )
        }
    with pytest.raises(InputValidationError, match="curation item ID"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fictional-agent",
            operations=(
                {"type": "items_update", "item_ids": [item_ids[2]], "acceptance": "included"},
                {"type": "items_update", "item_ids": [99999], "acceptance": "excluded"},
            ),
        )
    assert service.get(created.id).current_revision == 0
    with connect_database(workspace.db_path) as connection:
        assert (
            connection.execute(
                "SELECT acceptance FROM curation_items WHERE id=?", (item_ids[2],)
            ).fetchone()[0]
            == "pending"
        )

    operations = (
        {
            "type": "article_candidates_update",
            "article_parse_id": 2,
            "acceptance": "included",
            "role": "main",
            "section": "main",
            "reason": "fictional bulk review",
        },
        {
            "type": "episode_merge",
            "source_episode_id": episode_ids[3],
            "target_episode_id": episode_ids[2],
            "reason": "fictional merge",
        },
        {
            "type": "episode_split",
            "source_episode_id": episode_ids[2],
            "item_ids": [item_ids[3]],
            "article_parse_ids": [3],
            "new_title": "fictional split",
            "order_state": "provisional",
            "order_source": "agent",
            "evidence": "fictional split",
        },
    )
    receipt = service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=operations,
    )
    replay = service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=operations,
    )
    assert receipt.revision == 1 and not receipt.reused
    assert replay.revision == 1 and replay.reused
    assert service.get(created.id).current_revision == 1
    assert service.episodes(created.id).total == 2


def test_article_order_accepts_one_thousand_entries(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    article_order = [
        {
            "parse_id": parse_id,
            "order_state": "unknown",
            "order_source": "unknown",
            "evidence": "fixture order evidence",
        }
        for parse_id in range(1, 1_001)
    ]

    with pytest.raises(InputValidationError, match="classification run was not found"):
        CurationService(workspace).create(
            classification_run_id=999_999,
            semantic_result_ids=(),
            article_order=article_order,
        )


def test_article_order_rejects_more_than_one_thousand_entries(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    article_order = [
        {
            "parse_id": parse_id,
            "order_state": "unknown",
            "order_source": "unknown",
            "evidence": "fixture order evidence",
        }
        for parse_id in range(1, 1_002)
    ]

    with pytest.raises(InputValidationError, match="article_order requires 1-1000 entries"):
        CurationService(workspace).create(
            classification_run_id=999_999,
            semantic_result_ids=(),
            article_order=article_order,
        )


def test_unicode_spans_correction_projection_and_author_override_are_scoped(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    with connect_database(workspace.db_path) as connection:
        connection.execute("INSERT INTO posts VALUES (13, 1, 4)")
        connection.execute(
            """INSERT INTO post_observations (
                id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, datetime_raw, uid, body, locator, deleted, body_state
            ) VALUES (4, 1, 13, 4, 4, '4', 'header', 'Fictional', 'trip-fixture',
                '2026/12/05', 'uid-4', 'source replacement\n  AA  ', 'a:4', 0, 'present')"""
        )
        _classification_post(connection, 204, 13, 4, "target_author", "not_listed")
        connection.commit()
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        item_by_parse: dict[int, sqlite3.Row] = {}
        for row in connection.execute(
            "SELECT * FROM curation_items WHERE curation_run_id=? "
            "AND article_parse_id IS NOT NULL ORDER BY id",
            (created.id,),
        ):
            item_by_parse.setdefault(int(row["article_parse_id"]), row)
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
        other_body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=2").fetchone()[0]
        )
        replacement_body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=4").fetchone()[0]
        )
        replacement_item = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=204",
                (created.id,),
            ).fetchone()[0]
        )
    body_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    other_sha = hashlib.sha256(other_body.encode("utf-8")).hexdigest()
    operations = (
        {
            "type": "article_candidates_update",
            "article_parse_id": 2,
            "acceptance": "included",
            "role": "main",
            "section": "main",
            "reason": "fictional article selection",
        },
        {
            "type": "item_spans_set",
            "item_id": int(item_by_parse[2]["id"]),
            "body_sha256": body_sha,
            "spans": [{"start_cp": 0, "end_cp": 2}, {"start_cp": 2, "end_cp": len(body)}],
        },
        {
            "type": "relation_add",
            "source_item_id": int(item_by_parse[3]["id"]),
            "target_item_id": int(item_by_parse[2]["id"]),
            "relation_type": "correction",
            "status": "applied",
            "reason": "fictional correction",
            "evidence_observation_ids": [1],
            "target_body_sha256": body_sha,
            "target_start_cp": 0,
            "target_end_cp": 2,
            "replacement_kind": "literal",
            "replacement_text": " \u3000\t\n序\n\t\u3000 ",
        },
        {
            "type": "relation_add",
            "source_item_id": replacement_item,
            "target_item_id": int(item_by_parse[2]["id"]),
            "relation_type": "correction",
            "status": "applied",
            "reason": "fictional source-post replacement",
            "evidence_observation_ids": [1],
            "target_body_sha256": body_sha,
            "target_start_cp": 3,
            "target_end_cp": 4,
            "replacement_kind": "source_body",
        },
        {
            "type": "author_override",
            "classification_post_id": 202,
            "actor_status": "target_author",
            "body_sha256": other_sha,
            "evidence_observation_ids": [1, 1],
            "reason": "fictional explicit author evidence",
        },
    )
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=operations,
    )
    projection = service.projection(
        created.id, body_item_id=int(item_by_parse[2]["id"]), body_chars=100
    )
    body_chunk = cast(dict[str, object], projection["body_chunk"])
    expected_body = " \u3000\t\n序\n\t\u3000 " + body[2:3] + replacement_body + body[4:]
    assert body_chunk["text"] == expected_body
    assert body_chunk["returned_chars"] == len(expected_body)
    with connect_database(workspace.db_path) as connection:
        stored_replacement = connection.execute(
            "SELECT replacement_text FROM curation_relations "
            "WHERE curation_run_id=? AND target_start_cp=0",
            (created.id,),
        ).fetchone()[0]
        classified = connection.execute(
            "SELECT actor_status FROM post_classifications WHERE id=202"
        ).fetchone()[0]
    assert stored_replacement == " \u3000\t\n序\n\t\u3000 "
    item = service.repository.list_items(
        created.id, limit=10, offset=0, episode_id=int(item_by_parse[3]["episode_id"])
    ).items
    overlaid = next(entry for entry in item if entry.classification_post_id == 202)
    assert classified == "other_author"
    assert overlaid.actor_status_i4a == "other_author"
    assert overlaid.actor_status_effective == "target_author"
    assert overlaid.stale is False
    reviews = service.reviews(created.id, limit=10)
    assert reviews.total == 3
    relation_reviews = [item for item in reviews.items if item.review_kind == "relation"]
    override_review = next(item for item in reviews.items if item.review_kind == "author_override")
    assert len(relation_reviews) == 2
    assert all(item.relation_type == "correction" for item in relation_reviews)
    assert all(item.status == "applied" for item in relation_reviews)
    assert all(item.evidence_observation_ids == (1,) for item in relation_reviews)
    assert override_review.status == "active"
    assert override_review.actor_status_i4a == "other_author"
    assert override_review.actor_status_effective == "target_author"
    assert override_review.evidence_observation_ids == (1,)
    assert service.reviews(created.id, limit=1, offset=0).total == 3
    assert service.reviews(created.id, review_kind="author_override", status="active").total == 1
    assert service.reviews(created.id, relation_type="correction").total == 2
    with connect_database(workspace.db_path) as connection:
        connection.execute("UPDATE post_observations SET body='changed fixture' WHERE id IN (2, 4)")
        connection.commit()
    stale_reviews = service.reviews(created.id, status="stale")
    assert stale_reviews.total == 2
    assert {item.review_kind for item in stale_reviews.items} == {"author_override", "relation"}
    assert all(item.current and item.stale for item in stale_reviews.items)


def test_edit_scope_and_span_validation_rejects_without_revision(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "workspace")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        item_id = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? AND article_parse_id=2",
                (created.id,),
            ).fetchone()[0]
        )
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
    with pytest.raises(InputValidationError, match="within the body"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fixture",
            operations=(
                {
                    "type": "item_spans_set",
                    "item_id": item_id,
                    "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                    "spans": [{"start_cp": 0, "end_cp": len(body) + 1}],
                },
            ),
        )
    with pytest.raises(InputValidationError, match="unknown field"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fixture",
            operations=(
                {
                    "type": "items_update",
                    "item_ids": [item_id],
                    "acceptance": "included",
                    "surprise": True,
                },
            ),
        )
    with pytest.raises(InputValidationError, match="evidence observation"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fixture",
            operations=(
                {
                    "type": "author_override",
                    "classification_post_id": 201,
                    "actor_status": "target_author",
                    "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    "evidence_observation_ids": [9999],
                    "reason": "invalid evidence fixture",
                },
            ),
        )
    with pytest.raises(InputValidationError, match="not found in this project"):
        service.get(9999)
    assert service.get(created.id).current_revision == 0


def test_create_rejects_wrong_article_scope_and_result_scope(tmp_path: Path) -> None:
    service = CurationService(_fixture(tmp_path / "workspace"))
    with pytest.raises(InputValidationError, match="every run article"):
        service.create(
            classification_run_id=1,
            semantic_result_ids=(1,),
            article_order=_order()[:1],
        )
    with pytest.raises(InputValidationError, match="belong to the selected project and run"):
        service.create(
            classification_run_id=1,
            semantic_result_ids=(999,),
            article_order=_order(),
        )


def test_full_projection_and_item_pages_follow_episode_and_section_order(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "projection-order")
    with connect_database(workspace.db_path) as connection:
        connection.execute("INSERT INTO posts VALUES (13, 1, 4)")
        connection.execute(
            """INSERT INTO post_observations (
                id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, datetime_raw, uid, body, locator, deleted, body_state
            ) VALUES (4, 1, 13, 4, 4, '4', 'header', 'Fictional', 'trip-fixture',
                '2026/12/05', 'uid-4', 'unassigned fixture', 'a:4', 0, 'present')"""
        )
        _classification_post(connection, 204, 13, 4, "target_author", "not_listed")
        connection.commit()
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    episode_rows = service.episodes(created.id, limit=10).items
    initial_ids = [episode.id for episode in episode_rows]

    def projection_pages() -> list[dict[str, object]]:
        result: list[dict[str, object]] = []
        page_offset = 0
        while True:
            page = service.projection(created.id, limit=2, offset=page_offset)
            entries = cast(list[dict[str, object]], page["items"])
            result.extend(entries)
            next_page = page["next_offset"]
            if next_page is None:
                return result
            page_offset = cast(int, next_page)

    def repository_pages() -> list[CurationItem]:
        result: list[CurationItem] = []
        page_offset = 0
        while True:
            page = service.repository.list_items(created.id, limit=2, offset=page_offset)
            result.extend(page.items)
            page_offset += len(page.items)
            if page_offset >= page.total:
                return result

    before_projection = projection_pages()
    before_repository = repository_pages()
    assert [cast(int, item["id"]) for item in before_projection] == [
        item.id for item in before_repository
    ]
    before_episode_ids = list(
        dict.fromkeys(
            cast(int, item["episode_id"])
            for item in before_projection
            if item["episode_id"] is not None
        )
    )
    assert before_episode_ids == initial_ids
    assert before_projection[-1]["episode_id"] is None
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "episodes_reorder",
                "episode_ids": list(reversed(initial_ids)),
                "order_state": "confirmed",
                "order_source": "agent",
                "evidence": "fictional explicit order",
            },
        ),
    )
    service.apply(
        curation_run_id=created.id,
        expected_revision=1,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "episode_create",
                "title": "fictional unknown-order episode",
                "order_state": "unknown",
                "order_source": "unknown",
                "evidence": "fictional order not established",
            },
        ),
    )
    with connect_database(workspace.db_path) as connection:
        unknown_episode_id = int(
            connection.execute(
                "SELECT id FROM curation_episodes WHERE curation_run_id=? AND created_revision=2",
                (created.id,),
            ).fetchone()[0]
        )
        item_ids = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items WHERE curation_run_id=? "
                "AND listed_post_id IS NOT NULL",
                (created.id,),
            )
        }
        unlisted_id = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=204",
                (created.id,),
            ).fetchone()[0]
        )
    parse_two_episode = next(
        episode for episode in episode_rows if episode.source_article_parse_id == 2
    )
    service.apply(
        curation_run_id=created.id,
        expected_revision=2,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [item_ids[101]],
                "acceptance": "pending",
                "role": "main",
                "section": "main",
                "reason": "fictional main section position",
            },
            {
                "type": "items_move",
                "item_ids": [unlisted_id],
                "episode_id": parse_two_episode.id,
                "section": "supplement",
                "role": "setting",
                "acceptance": "pending",
                "reason": "fictional supplement section position",
            },
            {
                "type": "items_move",
                "item_ids": [item_ids[103]],
                "episode_id": unknown_episode_id,
                "section": "main",
                "role": "reference",
                "acceptance": "pending",
                "reason": "fictional unknown-order placement",
            },
        ),
    )

    projection_items = projection_pages()
    listed_items = repository_pages()
    assert [cast(int, item["id"]) for item in projection_items] == [
        item.id for item in listed_items
    ]
    projected_episode_ids = [
        cast(int, item["episode_id"]) for item in projection_items if item["episode_id"] is not None
    ]
    grouped_episode_ids = list(dict.fromkeys(projected_episode_ids))
    ordered_episodes = service.episodes(created.id, limit=10).items
    assert grouped_episode_ids == [
        episode.id for episode in ordered_episodes if episode.id in grouped_episode_ids
    ]
    assert ordered_episodes[-1].id == unknown_episode_id
    assert ordered_episodes[-1].episode_order is None
    assert ordered_episodes[-1].order_state == "unknown"
    assert projection_items[-1]["episode_id"] is None
    episode_order = {episode.id: episode for episode in ordered_episodes}
    for item in projection_items:
        episode_id = item["episode_id"]
        if episode_id is None:
            assert item["episode_order"] is None
            assert item["order_state"] is None
        else:
            episode = episode_order[cast(int, episode_id)]
            assert item["episode_order"] == episode.episode_order
            assert item["order_state"] == episode.order_state
    section_by_episode: dict[int, list[str]] = {}
    for item in projection_items:
        if item["episode_id"] is not None:
            section_by_episode.setdefault(cast(int, item["episode_id"]), []).append(
                str(item["section"])
            )
    assert section_by_episode[parse_two_episode.id] == ["main", "supplement", "none"]


@pytest.mark.parametrize(
    ("acceptance", "role", "section"),
    (("excluded", "notice", "none"), ("pending", "setting", "supplement")),
)
def test_article_bulk_update_preserves_individual_reviewed_state(
    tmp_path: Path, acceptance: str, role: str, section: str
) -> None:
    service = CurationService(_fixture(tmp_path / f"bulk-{acceptance}-{role}"))
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    candidate = next(
        item
        for item in service.repository.list_items(created.id, limit=10, offset=0).items
        if item.article_parse_id == 2 and item.eligibility == "candidate"
    )
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [candidate.id],
                "acceptance": acceptance,
                "role": role,
                "section": section,
                "reason": "fictional individual decision",
            },
        ),
    )
    with pytest.raises(InputValidationError, match="no pending provisional candidates"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "article_candidates_update",
                    "article_parse_id": 2,
                    "acceptance": "included",
                    "role": "main",
                    "section": "main",
                    "reason": "fictional bulk selection",
                },
            ),
        )
    current = next(
        item
        for item in service.repository.list_items(created.id, limit=10, offset=0).items
        if item.id == candidate.id
    )
    assert (current.acceptance, current.role, current.section) == (acceptance, role, section)
    assert service.get(created.id).current_revision == 1


def test_span_update_must_retain_applied_correction_or_unapply_first(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "span-correction-order")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items WHERE curation_run_id=? "
                "AND listed_post_id IS NOT NULL",
                (created.id,),
            )
        }
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "relation_add",
                "source_item_id": items[103],
                "target_item_id": items[101],
                "relation_type": "correction",
                "status": "applied",
                "reason": "fictional correction",
                "evidence_observation_ids": [1],
                "target_body_sha256": digest,
                "target_start_cp": 0,
                "target_end_cp": 2,
                "replacement_kind": "literal",
                "replacement_text": " \u3000\t\n序\n\t\u3000 ",
            },
        ),
    )
    with pytest.raises(InputValidationError, match="span would exclude an applied correction"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "item_spans_set",
                    "item_id": items[101],
                    "body_sha256": digest,
                    "spans": [{"start_cp": 2, "end_cp": len(body)}],
                },
            ),
        )
    with connect_database(workspace.db_path) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM curation_item_spans WHERE curation_item_id=?",
                (items[101],),
            ).fetchone()[0]
            == 0
        )
    assert service.get(created.id).current_revision == 1
    service.apply(
        curation_run_id=created.id,
        expected_revision=1,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "relation_status",
                "relation_id": 1,
                "status": "pending",
            },
            {
                "type": "item_spans_set",
                "item_id": items[101],
                "body_sha256": digest,
                "spans": [{"start_cp": 2, "end_cp": len(body)}],
            },
        ),
    )
    projection = service.projection(created.id, body_item_id=items[101], body_chars=100)
    chunk = cast(dict[str, object], projection["body_chunk"])
    assert chunk["text"] == body[2:]
    assert service.get(created.id).current_revision == 2


def test_pending_correction_can_be_completed_and_applied_without_losing_history(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "complete-correction")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items WHERE curation_run_id=? "
                "AND listed_post_id IS NOT NULL",
                (created.id,),
            )
        }
        source_item = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=203",
                (created.id,),
            ).fetchone()[0]
        )
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "relation_add",
                "source_item_id": items[103],
                "target_item_id": items[101],
                "relation_type": "correction",
                "status": "pending",
                "reason": "fictional correction notice",
                "evidence_observation_ids": [1],
            },
        ),
    )
    pending = service.reviews(created.id, relation_type="correction").items[0]
    with pytest.raises(InputValidationError, match="complete replacement range"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {"type": "relation_status", "relation_id": pending.id, "status": "applied"},
            ),
        )
    service.apply(
        curation_run_id=created.id,
        expected_revision=1,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "relation_update",
                "relation_id": pending.id,
                "target_body_sha256": digest,
                "target_start_cp": 0,
                "target_end_cp": 2,
                "replacement_kind": "literal",
                "replacement_text": " \u3000\t\n\u5e8f\n\t\u3000 ",
                "reason": "fictional corrected text established",
                "evidence_observation_ids": [3, 2, 3],
            },
            {"type": "relation_status", "relation_id": pending.id, "status": "applied"},
        ),
    )
    applied = next(
        review
        for review in service.reviews(created.id, relation_type="correction").items
        if review.id == pending.id
    )
    assert applied.status == "applied"
    assert applied.evidence_observation_ids == (1, 3, 2)
    projection = service.projection(created.id, body_item_id=items[101], body_chars=100)
    chunk = cast(dict[str, object], projection["body_chunk"])
    assert chunk["text"] == " \u3000\t\n序\n\t\u3000 " + body[2:]
    with connect_database(workspace.db_path) as connection:
        revisions = connection.execute(
            "SELECT operations_json FROM curation_revisions WHERE curation_run_id=? "
            "ORDER BY revision",
            (created.id,),
        ).fetchall()
        evidence = json.loads(
            connection.execute(
                "SELECT evidence_json FROM curation_relations WHERE id=?", (pending.id,)
            ).fetchone()[0]
        )
        stored_replacement = connection.execute(
            "SELECT replacement_text FROM curation_relations WHERE id=?", (pending.id,)
        ).fetchone()[0]
    assert json.loads(str(revisions[0]["operations_json"]))[0]["reason"] == (
        "fictional correction notice"
    )
    assert json.loads(str(revisions[0]["operations_json"]))[0]["evidence_observation_ids"] == [1]
    assert json.loads(str(revisions[1]["operations_json"]))[0]["type"] == "relation_update"
    assert json.loads(str(revisions[1]["operations_json"]))[0]["evidence_observation_ids"] == [
        3,
        2,
        3,
    ]
    assert json.loads(str(revisions[1]["operations_json"]))[0]["replacement_text"] == (
        " \u3000\t\n序\n\t\u3000 "
    )
    assert stored_replacement == " \u3000\t\n序\n\t\u3000 "
    assert evidence == {"observation_ids": [1, 3, 2]}
    with pytest.raises(InputValidationError, match="already exists"):
        service.apply(
            curation_run_id=created.id,
            expected_revision=2,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "relation_add",
                    "source_item_id": items[103],
                    "target_item_id": items[101],
                    "relation_type": "correction",
                    "status": "pending",
                    "reason": "fictional duplicate relation",
                    "evidence_observation_ids": [2],
                },
            ),
        )
    service.apply(
        curation_run_id=created.id,
        expected_revision=2,
        actor_label="fictional-agent",
        operations=(
            {
                "type": "relation_add",
                "source_item_id": source_item,
                "target_item_id": items[101],
                "relation_type": "correction",
                "status": "pending",
                "reason": "fictional distinct correction source",
                "evidence_observation_ids": [2],
            },
        ),
    )
    assert service.reviews(created.id, relation_type="correction").total == 2


def test_apply_deduplicates_only_evidence_ids_and_replays_the_same_request(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "duplicate-evidence")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO post_observations (
                id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                name_raw, trip, datetime_raw, uid, body, locator, deleted, body_state
            ) VALUES (99, 2, NULL, 1, 99, '99', 'header', 'Fictional', 'trip-fixture',
                '2026/12/05', 'uid-99', 'out-of-run evidence', 'a:99', 0, 'present')"""
        )
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items "
                "WHERE curation_run_id=? AND listed_post_id IS NOT NULL",
                (created.id,),
            )
        }
        episode_id = int(
            connection.execute(
                "SELECT episode_id FROM curation_items WHERE id=?", (items[101],)
            ).fetchone()[0]
        )
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=2").fetchone()[0]
        )
        target_body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
    operations = (
        {
            "type": "relation_add",
            "source_item_id": items[103],
            "target_item_id": items[101],
            "relation_type": "correction",
            "status": "pending",
            "reason": "fictional correction evidence",
            "evidence_observation_ids": [3, 1, 3, 1],
        },
        {
            "type": "author_override",
            "classification_post_id": 202,
            "actor_status": "target_author",
            "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "evidence_observation_ids": [2, 1, 2],
            "reason": "fictional author evidence",
        },
        {
            "type": "relation_add",
            "source_item_id": items[102],
            "target_item_id": items[101],
            "relation_type": "duplicate",
            "status": "pending",
            "reason": "fictional relation without evidence",
            "evidence_observation_ids": [],
        },
    )
    first = service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=operations,
    )
    replay = service.apply(
        curation_run_id=created.id,
        expected_revision=0,
        actor_label="fictional-agent",
        operations=operations,
    )
    assert first.revision == 1 and not first.reused
    assert replay.revision == 1 and replay.reused
    with connect_database(workspace.db_path) as connection:
        relation_evidence = json.loads(
            connection.execute(
                "SELECT evidence_json FROM curation_relations WHERE curation_run_id=?",
                (created.id,),
            ).fetchone()[0]
        )
        override_evidence = json.loads(
            connection.execute(
                "SELECT evidence_observation_ids_json FROM curation_author_overrides "
                "WHERE curation_run_id=?",
                (created.id,),
            ).fetchone()[0]
        )
        revision_operations = json.loads(
            connection.execute(
                "SELECT operations_json FROM curation_revisions WHERE curation_run_id=?",
                (created.id,),
            ).fetchone()[0]
        )
        empty_evidence = json.loads(
            connection.execute(
                "SELECT evidence_json FROM curation_relations "
                "WHERE curation_run_id=? ORDER BY id DESC LIMIT 1",
                (created.id,),
            ).fetchone()[0]
        )
    assert relation_evidence == {"observation_ids": [3, 1]}
    assert override_evidence == [2, 1]
    assert revision_operations[0]["evidence_observation_ids"] == [3, 1, 3, 1]
    assert revision_operations[1]["evidence_observation_ids"] == [2, 1, 2]
    assert empty_evidence == {"observation_ids": []}
    with pytest.raises(
        InputValidationError, match=r"operation index 0.*type=author_override.*positive"
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "author_override",
                    "classification_post_id": 202,
                    "actor_status": "target_author",
                    "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    "evidence_observation_ids": [0],
                    "reason": "fictional invalid evidence",
                },
            ),
        )
    with pytest.raises(
        InputValidationError,
        match=(
            r"operation index 0.*type=author_override.*"
            r"evidence_observation_ids must not be empty"
        ),
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "author_override",
                    "classification_post_id": 202,
                    "actor_status": "target_author",
                    "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    "evidence_observation_ids": [],
                    "reason": "fictional empty author evidence",
                },
            ),
        )
    with pytest.raises(
        InputValidationError,
        match=r"operation index 0.*type=author_override.*original thread parses",
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "author_override",
                    "classification_post_id": 202,
                    "actor_status": "target_author",
                    "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    "evidence_observation_ids": [99],
                    "reason": "fictional out-of-run evidence",
                },
            ),
        )
    pending_correction_id = next(
        review.id
        for review in service.reviews(created.id, relation_type="correction").items
        if review.status == "pending"
    )
    with pytest.raises(
        InputValidationError,
        match=(
            r"operation index 0.*type=relation_update.*"
            r"evidence_observation_ids must not be empty"
        ),
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "relation_update",
                    "relation_id": pending_correction_id,
                    "target_body_sha256": hashlib.sha256(target_body.encode("utf-8")).hexdigest(),
                    "target_start_cp": 0,
                    "target_end_cp": 1,
                    "replacement_kind": "literal",
                    "replacement_text": "fictional correction",
                    "reason": "fictional missing update evidence",
                    "evidence_observation_ids": [],
                },
            ),
        )
    with pytest.raises(
        InputValidationError,
        match=r"operation index 0.*type=relation_add.*at most 50 IDs",
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "relation_add",
                    "source_item_id": items[103],
                    "target_item_id": items[101],
                    "relation_type": "correction",
                    "status": "pending",
                    "reason": "fictional over-limit evidence",
                    "evidence_observation_ids": [1] * 51,
                },
            ),
        )
    with pytest.raises(
        InputValidationError, match=r"operation index 0.*type=items_reorder.*duplicate"
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=1,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "items_reorder",
                    "episode_id": episode_id,
                    "section": "main",
                    "item_ids": [items[101], items[101]],
                },
            ),
        )
    assert service.get(created.id).current_revision == 1


def test_literal_correction_keeps_nonempty_contract_for_whitespace_only_text(
    tmp_path: Path,
) -> None:
    workspace = _fixture(tmp_path / "blank-literal")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with connect_database(workspace.db_path) as connection:
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items "
                "WHERE curation_run_id=? AND listed_post_id IS NOT NULL",
                (created.id,),
            )
        }
        body = str(
            connection.execute("SELECT body FROM post_observations WHERE id=1").fetchone()[0]
        )
    with pytest.raises(
        InputValidationError,
        match=r"operation index 0.*type=relation_add.*replacement_text must be non-empty",
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "relation_add",
                    "source_item_id": items[103],
                    "target_item_id": items[101],
                    "relation_type": "correction",
                    "status": "applied",
                    "reason": "fictional blank replacement",
                    "evidence_observation_ids": [1],
                    "target_body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    "target_start_cp": 0,
                    "target_end_cp": 1,
                    "replacement_kind": "literal",
                    "replacement_text": " \t\n\u3000",
                },
            ),
        )
    assert service.get(created.id).current_revision == 0


def test_apply_prevalidation_reports_operation_index_and_safe_type(tmp_path: Path) -> None:
    service = CurationService(_fixture(tmp_path / "prevalidation-index"))
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    with pytest.raises(
        InputValidationError,
        match=r"operation index 1.*type=unsupported.*unsupported operation type",
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fictional-agent",
            operations=(
                {"type": "relation_status", "relation_id": 1, "status": "pending"},
                {"type": "unsupported", "payload": "fictional private value"},
            ),
        )
    assert service.get(created.id).current_revision == 0


def test_apply_later_operation_failure_rolls_back_earlier_edits(tmp_path: Path) -> None:
    workspace = _fixture(tmp_path / "operation-rollback")
    service = CurationService(workspace)
    created = service.create(
        classification_run_id=1, semantic_result_ids=(1, 2), article_order=_order()
    )
    item = next(
        item
        for item in service.repository.list_items(created.id, limit=20, offset=0).items
        if item.listed_post_id == 101
    )
    item_id = item.id
    with pytest.raises(
        InputValidationError,
        match=r"operation index 1.*type=items_update.*acceptance",
    ):
        service.apply(
            curation_run_id=created.id,
            expected_revision=0,
            actor_label="fictional-agent",
            operations=(
                {
                    "type": "items_update",
                    "item_ids": [item_id],
                    "acceptance": "excluded",
                    "reason": "fictional first edit",
                },
                {
                    "type": "items_update",
                    "item_ids": [item_id],
                    "acceptance": "invalid",
                    "reason": "fictional invalid second edit",
                },
            ),
        )
    current = next(
        item
        for item in service.repository.list_items(created.id, limit=20, offset=0).items
        if item.id == item_id
    )
    assert current.acceptance == "pending"
    assert service.get(created.id).current_revision == 0
