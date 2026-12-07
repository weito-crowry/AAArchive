import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from aaarchive.classification import repository as classification_repository
from aaarchive.classification.models import AuthorCapAlias
from aaarchive.classification.rules import build_classification_plan
from aaarchive.classification.service import ClassificationService
from aaarchive.database import connect_database
from aaarchive.errors import InputValidationError
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_RAW = b"<html><body>fictional-classification-fixture</body></html>"
_CREATED_AT = "2026-12-04T00:00:00+00:00"


@dataclass(frozen=True)
class _Scenario:
    workspace: Workspace
    thread_parse_ids: tuple[int, ...]
    article_parse_ids: tuple[int, ...]
    match_run_ids: tuple[int, ...]


def _scenario(root: Path) -> _Scenario:
    workspace = Workspace.init(root, "架空I4-A分類fixture")
    artifact = RawStore(root).store(_RAW)
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        parses = (
            (1, "thread", "succeeded", "https://fictional.test/thread/one"),
            (2, "thread", "partial", "https://fictional.test/thread/one?copy=2"),
            (3, "thread", "succeeded", "https://fictional.test/thread/two"),
            (4, "aggregator_article", "succeeded", "https://aggregate.test/article/one"),
            (5, "aggregator_article", "succeeded", "https://aggregate.test/article/two"),
        )
        for parse_id, page_kind, status, url in parses:
            connection.execute(
                """INSERT INTO fetch_records (
                    id, project_id, source_kind, requested_url, final_url, import_name,
                    started_at, finished_at, http_status, content_type, charset_hint,
                    artifact_sha256, status, error_kind, error_message
                ) VALUES (?, ?, 'http', ?, ?, NULL, ?, ?, 200, 'text/html', 'utf-8', ?,
                          'succeeded', NULL, NULL)""",
                (
                    parse_id,
                    workspace.project.id,
                    url,
                    url,
                    _CREATED_AT,
                    _CREATED_AT,
                    artifact.sha256,
                ),
            )
            connection.execute(
                """INSERT INTO parse_records VALUES (
                    ?, ?, ?, ?, ?, 'fictional', '1', ?, '架空fixture', 'utf-8',
                    'http_charset', ?, ?, 1, ?
                )""",
                (
                    parse_id,
                    parse_id,
                    artifact.sha256,
                    url,
                    url,
                    page_kind,
                    f"fixture-fingerprint-{parse_id}",
                    status,
                    _CREATED_AT,
                ),
            )
        connection.executemany(
            "INSERT INTO boards VALUES (?, 'fictional', ?, ?)",
            (
                (1, "board-one", "https://fictional.test/board/one"),
                (2, "board-two", "https://fictional.test/board/two"),
            ),
        )
        connection.executemany(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
            (
                (1, 1, "thread-one", "架空thread one", "https://fictional.test/thread/one"),
                (2, 2, "thread-two", "架空thread two", "https://fictional.test/thread/two"),
            ),
        )
        connection.executemany(
            "INSERT INTO thread_observations VALUES (?, ?, ?, ?, ?, ?, '{}')",
            (
                (1, 1, 1, "架空thread one", "https://fictional.test/thread/one", "thread-one"),
                (
                    2,
                    2,
                    1,
                    "架空thread one",
                    "https://fictional.test/thread/one?copy=2",
                    "thread-one",
                ),
                (3, 3, 2, "架空thread two", "https://fictional.test/thread/two", "thread-two"),
            ),
        )
        connection.executemany(
            "INSERT INTO posts VALUES (?, ?, ?)",
            (
                (1, 1, 7),
                (2, 2, 7),
                (3, 1, 8),
                (4, 1, 9),
                (5, 1, 10),
                (6, 1, 11),
                (7, 1, 12),
                (8, 1, 13),
                (9, 1, 14),
            ),
        )
        observations = (
            (1, 1, 1, 1, 7, "trip-author", "uid-author", "same\nfictional body"),
            (2, 2, 1, 1, 7, "trip-author", "uid-author", "same\r\nfictional body"),
            (3, 3, 2, 1, 7, "trip-reader", "uid-reader", "fictional reader body"),
            (4, 1, 3, 2, 8, None, "uid-only-target", "fictional uid only body"),
            (5, 1, 4, 3, 9, "trip-author-old", "uid-old", "fictional alias body"),
            (6, 1, 5, 4, 10, "trip-author", "uid-unlisted", "fictional unlisted body"),
            (7, 1, 6, 5, 11, "trip-author", "uid-conflict", "fictional version A"),
            (8, 2, 6, 2, 11, "trip-reader", "uid-conflict", "fictional version B"),
            (9, 1, 7, 6, 12, "trip-author", "uid-decision", "fictional decision body"),
            (10, 1, 8, 7, 13, "trip-author", "uid-evidence", "fictional evidence body"),
            (11, 1, 9, 8, 14, "trip-author", "uid-not-listed", "fictional last body"),
        )
        for observation_id, parse_id, post_id, ordinal, number, trip, uid, body in observations:
            connection.execute(
                """INSERT INTO post_observations (
                    id, parse_id, post_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator,
                    deleted, body_state
                ) VALUES (?, ?, ?, ?, ?, ?, 'fictional header', 'Fictional', ?, NULL,
                          '2026/12/04', NULL, ?, ?, ?, 0, 'present')""",
                (
                    observation_id,
                    parse_id,
                    post_id,
                    ordinal,
                    number,
                    str(number),
                    trip,
                    uid,
                    body,
                    f"a:{number}",
                ),
            )
        connection.executemany(
            "INSERT INTO aggregate_articles VALUES (?, 'fictional', ?, ?)",
            (
                (1, "article-one", "https://aggregate.test/article/one"),
                (2, "article-two", "https://aggregate.test/article/two"),
            ),
        )
        connection.executemany(
            "INSERT INTO article_observations VALUES (?, ?, ?, ?, NULL, NULL, '{}')",
            ((1, 4, 1, "架空article one"), (2, 5, 2, "架空article two")),
        )
        listed_rows: tuple[tuple[int, int, int, int, int | None, str, str], ...] = (
            (101, 4, 1, 1, 7, "trip-author", "uid-author"),
            (102, 4, 1, 2, 7, "trip-reader", "uid-reader"),
            (103, 5, 2, 1, 7, "trip-author", "uid-author"),
            (104, 5, 2, 2, 9, "trip-author-old", "uid-old"),
            (105, 5, 2, 3, 10, "trip-author", "uid-unlisted"),
            (106, 5, 2, 4, 11, "trip-author", "uid-conflict"),
            (107, 5, 2, 5, 12, "trip-author", "uid-decision"),
            (108, 5, 2, 6, 13, "trip-author", "uid-evidence"),
            (109, 5, 2, 7, 9, "trip-author", "uid-multi"),
            (110, 5, 2, 8, None, "trip-author", "uid-no-match"),
        )
        for listed_id, parse_id, article_id, ordinal, listed_number, trip, uid in listed_rows:
            connection.execute(
                """INSERT INTO listed_posts (
                    id, parse_id, article_id, ordinal, original_number, number_raw, header_raw,
                    name_raw, trip, email, datetime_raw, datetime_iso, uid, body, locator,
                    body_state
                ) VALUES (?, ?, ?, ?, ?, ?, 'fictional listed header', 'Fictional', ?,
                          NULL, '2026/12/04', NULL, ?, 'fictional listed body', ?, 'present')""",
                (
                    listed_id,
                    parse_id,
                    article_id,
                    ordinal,
                    listed_number,
                    None if listed_number is None else str(listed_number),
                    trip,
                    uid,
                    f"dt:{ordinal}",
                ),
            )
        connection.executemany(
            """INSERT INTO match_runs (
                id, project_id, article_parse_id, candidate_parse_ids_json, rules_revision,
                input_fingerprint, status, summary_json, created_at
            ) VALUES (?, ?, ?, '[1,2,3]', 'i3-match-3', ?, 'partial', '{}', ?)""",
            (
                (21, workspace.project.id, 4, "run-fingerprint-21", _CREATED_AT),
                (22, workspace.project.id, 5, "run-fingerprint-22", _CREATED_AT),
            ),
        )
        candidate_data: tuple[tuple[int, int, int, int | None, str, dict[str, Any]], ...] = (
            (201, 21, 101, 1, "matched", _evidence([1, 2], [1, 2])),
            (202, 21, 101, 3, "conflict", _evidence([3], [3], ["number"])),
            (203, 21, 102, 3, "matched", _evidence([3], [3])),
            (204, 22, 103, 1, "matched", _evidence([1, 2], [1, 2])),
            (205, 22, 104, 5, "ambiguous", _evidence([5], [1])),
            (206, 22, 105, 6, "matched", _evidence([6], [1])),
            (207, 22, 106, 7, "matched", _evidence([7, 8], [1, 2])),
            (208, 22, 107, 9, "matched", _evidence([9], [1])),
            (209, 22, 107, 3, "ambiguous", _evidence([3], [3])),
            (210, 22, 108, 10, "matched", _evidence([10], [1], ["trip"])),
            (211, 22, 109, 5, "matched", _evidence([5], [1])),
            (212, 22, 109, 9, "matched", _evidence([9], [1])),
            (213, 22, 110, None, "unmatched", _evidence([], [])),
        )
        for (
            candidate_id,
            run_id,
            listed_id,
            candidate_observation_id,
            status,
            evidence,
        ) in candidate_data:
            connection.execute(
                """INSERT INTO match_candidates (
                    id, match_run_id, listed_post_id, post_observation_id,
                    mechanical_status, evidence_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    candidate_id,
                    run_id,
                    listed_id,
                    candidate_observation_id,
                    status,
                    json.dumps(evidence, sort_keys=True),
                    _CREATED_AT,
                ),
            )
        connection.execute(
            """INSERT INTO match_decisions (
                id, match_candidate_id, decision, actor, reason, revision, created_at
            ) VALUES (301, 206, 'reject', 'human', 'fictional rejection', 1, ?)""",
            (_CREATED_AT,),
        )
        connection.execute(
            """INSERT INTO match_decisions (
                id, match_candidate_id, decision, actor, reason, revision, created_at
            ) VALUES (302, 209, 'adopt', 'agent', 'fictional alternative adoption', 1, ?)""",
            (_CREATED_AT,),
        )
        connection.commit()
    return _Scenario(workspace, (1, 2, 3), (4, 5), (21, 22))


def _evidence(
    observation_ids: list[int], parse_ids: list[int], conflicts: list[str] | None = None
) -> dict[str, Any]:
    return {
        "conflicts": conflicts or [],
        "observation_ids": observation_ids,
        "parse_ids": parse_ids,
        "observation_evidence": [
            {
                "observation_id": observation_id,
                "parse_id": parse_id,
                "ordinal": index + 1,
                "conflicts": [],
                "body_state": "present",
            }
            for index, (observation_id, parse_id) in enumerate(
                zip(observation_ids, parse_ids, strict=False)
            )
        ],
    }


def _create_identity(service: ClassificationService) -> Any:
    return service.create_author_identity(
        label="Fictional target author",
        trip_aliases=("trip-author", "trip-author-old"),
        configured_by="user",
        evidence="fictional user-provided trip identity",
    )


def _create_run(
    service: ClassificationService,
    scenario: _Scenario,
    identity_id: int,
    *,
    coverage: str = "complete",
) -> Any:
    return service.create_run(
        author_identity_id=identity_id,
        thread_parse_ids=scenario.thread_parse_ids,
        article_parse_ids=scenario.article_parse_ids,
        selected_match_run_ids=scenario.match_run_ids,
        article_coverage=coverage,
    )


def _make_candidate_202_an_alternative(
    scenario: _Scenario, *, observation_id: int, parse_id: int
) -> None:
    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute(
            """UPDATE match_candidates
               SET post_observation_id = ?, mechanical_status = 'ambiguous', evidence_json = ?
               WHERE id = 202""",
            (
                observation_id,
                json.dumps(_evidence([observation_id], [parse_id]), sort_keys=True),
            ),
        )
        connection.commit()


def test_candidate_without_stable_post_id_is_held_with_references_preserved(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute("UPDATE post_observations SET post_id = NULL WHERE id = 1")
        connection.commit()

    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id)

    with connect_database(scenario.workspace.db_path) as connection:
        item = connection.execute(
            """SELECT resolution_status, reason_code FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 101""",
            (run.id,),
        ).fetchone()
        references = connection.execute(
            """SELECT c.match_candidate_id, c.original_post_id,
                          c.original_post_observation_id
               FROM classification_listed_candidates AS c
               JOIN classification_listed_items AS li
                 ON li.id = c.classification_listed_item_id
               WHERE li.classification_run_id = ? AND li.listed_post_id = 101
               ORDER BY c.match_candidate_id""",
            (run.id,),
        ).fetchall()

    assert tuple(item) == ("held", "stable_post_id_missing")
    assert [tuple(row) for row in references] == [(201, None, 1), (202, 2, 3)]


def test_active_hold_dominates_adopt_on_the_same_listed_row(tmp_path: Path) -> None:
    scenario = _scenario(tmp_path / "workspace")
    with connect_database(scenario.workspace.db_path) as connection:
        connection.executemany(
            """INSERT INTO match_decisions (
                match_candidate_id, decision, actor, reason, revision, created_at
            ) VALUES (?, ?, ?, ?, 1, ?)""",
            (
                (201, "adopt", "agent", "fictional adoption", _CREATED_AT),
                (202, "hold", "human", "fictional hold", _CREATED_AT),
            ),
        )
        connection.commit()

    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id)

    with connect_database(scenario.workspace.db_path) as connection:
        item = connection.execute(
            """SELECT resolution_status, reason_code FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 101""",
            (run.id,),
        ).fetchone()

    assert tuple(item) == ("held", "active_decision_conflict")


def test_adopt_does_not_resolve_multiple_remaining_matched_candidates(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute(
            "UPDATE match_candidates SET mechanical_status = 'matched' WHERE id = 209"
        )
        connection.commit()

    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id)

    with connect_database(scenario.workspace.db_path) as connection:
        item = connection.execute(
            """SELECT resolution_status, reason_code, match_candidate_id
               FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 107""",
            (run.id,),
        ).fetchone()

    assert tuple(item) == ("held", "multiple_matched_candidates", None)


def test_explicit_rejection_leaves_one_provisional_match_and_unique_adopt_remains_valid(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    with connect_database(scenario.workspace.db_path) as connection:
        connection.executemany(
            """INSERT INTO match_decisions (
                match_candidate_id, decision, actor, reason, revision, created_at
            ) VALUES (?, ?, ?, ?, 1, ?)""",
            (
                (212, "reject", "human", "fictional rejection", _CREATED_AT),
                (203, "adopt", "agent", "fictional unique adoption", _CREATED_AT),
            ),
        )
        connection.commit()

    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id)

    with connect_database(scenario.workspace.db_path) as connection:
        rejected_alternative = connection.execute(
            """SELECT resolution_status, reason_code, match_candidate_id
               FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 109""",
            (run.id,),
        ).fetchone()
        uniquely_adopted = connection.execute(
            """SELECT resolution_status, reason_code, match_candidate_id
               FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 102""",
            (run.id,),
        ).fetchone()

    assert tuple(rejected_alternative) == (
        "linked",
        "unique_after_recorded_rejections",
        211,
    )
    assert tuple(uniquely_adopted) == ("linked", "active_adoption", 203)


def test_representative_observation_prefers_quality_then_higher_parse_and_observation_ids(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    value = service.repository.load_input(
        author_identity_id=identity.id,
        thread_parse_ids=scenario.thread_parse_ids,
        article_parse_ids=scenario.article_parse_ids,
        selected_match_run_ids=scenario.match_run_ids,
        article_coverage="complete",
    )

    partial_priority_plan = build_classification_plan(value)
    partial_priority_post = next(post for post in partial_priority_plan.posts if post.post_id == 1)
    assert partial_priority_post.selected_observation_id == 1

    observation_one = next(item for item in value.observations if item.id == 1)
    observation_two = next(item for item in value.observations if item.id == 2)
    higher_observation_id = replace(observation_two, id=90, ordinal=90)
    higher_observation_id_lower_parse = replace(observation_one, id=100, ordinal=100)
    thread_parses = tuple(
        replace(item, status="succeeded") if item.id == 2 else item for item in value.thread_parses
    )
    tied_quality_value = replace(
        value,
        thread_parses=thread_parses,
        observations=value.observations
        + (higher_observation_id, higher_observation_id_lower_parse),
    )

    tied_priority_plan = build_classification_plan(tied_quality_value)
    tied_priority_post = next(post for post in tied_priority_plan.posts if post.post_id == 1)

    assert tied_priority_post.selected_observation_id == 90
    assert any(
        item.post_observation_id == 90
        and item.role == "selected"
        and item.selection_reason == "best_available_observation"
        for item in tied_priority_post.observations
    )


def test_snapshot_separates_author_listing_work_and_preserves_duplicate_references(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)

    run = _create_run(service, scenario, identity.id)

    assert run.status == "partial"
    assert run.summary["original_post_count"] == 9
    assert run.summary["original_observation_count"] == 11
    assert run.summary["target_author_count"] == 6
    assert run.summary["other_author_count"] == 1
    assert run.summary["unknown_author_count"] == 2
    assert run.summary["listed_original_post_count"] == 2
    assert run.summary["not_listed_original_post_count"] == 2
    assert run.summary["unknown_listing_post_count"] == 5
    assert run.summary["target_author_not_listed_count"] == 1
    assert run.summary["listing_occurrence_count"] == 3
    assert run.summary["duplicate_listing_occurrence_count"] == 1
    assert run.summary["held_listing_count"] == 7

    author_page = service.list_posts(run.id, actor_status="target_author", limit=50)
    target_by_id = {item.post_id: item for item in author_page.items}
    assert set(target_by_id) == {1, 4, 5, 7, 8, 9}
    assert target_by_id[1].listing_status == "listed"
    assert target_by_id[1].work_belonging == "target"
    assert target_by_id[1].actor_origin == "deterministic"
    assert target_by_id[1].listing_origin == "deterministic"
    assert target_by_id[1].work_origin == "deterministic"
    assert target_by_id[1].post_kind == "unknown"
    assert target_by_id[1].post_kind_origin == "default"
    assert target_by_id[1].acceptance == "pending"
    assert target_by_id[1].acceptance_origin == "default"
    assert target_by_id[4].listing_status == "unknown"
    assert target_by_id[4].work_belonging == "unknown"
    assert target_by_id[9].listing_status == "not_listed"
    assert target_by_id[9].work_belonging == "unknown"
    assert target_by_id[5].listing_status == "unknown"
    assert target_by_id[5].work_belonging == "unknown"
    assert target_by_id[5].post_kind == "unknown"
    assert target_by_id[7].listing_status == "unknown"

    unknown_page = service.list_posts(run.id, actor_status="unknown", limit=50)
    unknown_by_id = {item.post_id: item for item in unknown_page.items}
    assert set(unknown_by_id) == {3, 6}
    assert unknown_by_id[3].actor_reason == "trip_missing_uid_not_used"
    assert unknown_by_id[6].hold_reason == "conflicting_observations"

    other_page = service.list_posts(run.id, actor_status="other_author", limit=50)
    same_number_items = [
        item for item in service.list_posts(run.id, limit=50).items if item.number == 7
    ]
    assert [item.post_id for item in other_page.items] == [2]
    assert {item.post_id for item in same_number_items} == {1, 2}

    duplicate = target_by_id[1]
    detail = service.get_post(run.id, duplicate.id, listing_limit=10, observation_limit=10)
    assert detail.listings.total == 2
    assert {item.listed_post_id for item in detail.listings.items} == {101, 103}
    assert detail.observations.total == 2
    assert {item.post_observation_id for item in detail.observations.items} == {1, 2}


def test_confirmed_listing_count_counts_selected_occurrences_not_alternatives(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    _make_candidate_202_an_alternative(scenario, observation_id=2, parse_id=2)
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id)

    listed = next(item for item in service.list_posts(run.id, limit=50).items if item.post_id == 1)
    detail = service.get_post(run.id, listed.id, listing_limit=10, observation_limit=10)

    assert listed.listing_reference_count == 3
    assert listed.confirmed_listing_count == 2
    assert detail.post.listing_reference_count == listed.listing_reference_count
    assert detail.post.confirmed_listing_count == listed.confirmed_listing_count
    assert detail.listings.total == 3
    assert [item.candidate_role for item in detail.listings.items] == [
        "selected",
        "alternative",
        "selected",
    ]


def test_not_listed_post_with_only_linked_row_alternative_has_no_confirmed_listing(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    _make_candidate_202_an_alternative(scenario, observation_id=11, parse_id=1)
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id)

    listed = next(item for item in service.list_posts(run.id, limit=50).items if item.post_id == 9)
    detail = service.get_post(run.id, listed.id, listing_limit=10, observation_limit=10)

    assert listed.listing_status == "not_listed"
    assert listed.listing_reference_count == 1
    assert listed.confirmed_listing_count == 0
    assert detail.post.listing_reference_count == listed.listing_reference_count
    assert detail.post.confirmed_listing_count == listed.confirmed_listing_count
    assert detail.listings.total == 1
    assert detail.listings.items[0].candidate_role == "alternative"
    assert detail.listings.items[0].resolution_status == "linked"


def test_incomplete_article_coverage_does_not_call_absent_posts_not_listed(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)

    run = _create_run(service, scenario, identity.id, coverage="partial")

    page = service.list_posts(run.id, listing_status="unknown", limit=50)
    by_id = {item.post_id: item for item in page.items}
    assert by_id[3].actor_status == "unknown"
    assert by_id[3].listing_status == "unknown"
    assert by_id[9].actor_status == "target_author"
    assert by_id[9].listing_status == "unknown"
    assert run.summary["target_author_not_listed_count"] == 0


def test_partial_article_parse_blocks_not_listed_even_when_scope_is_complete(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute("UPDATE parse_records SET status = 'partial' WHERE id = 5")
        connection.commit()

    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    run = _create_run(service, scenario, identity.id, coverage="complete")

    target_posts = service.list_posts(run.id, actor_status="target_author", limit=50)
    target_by_id = {item.post_id: item for item in target_posts.items}
    assert target_by_id[9].listing_status == "unknown"
    assert target_by_id[9].listing_reason == "article_parse_incomplete"
    assert run.summary["target_author_not_listed_count"] == 0
    assert run.status == "partial"


def test_same_input_reuses_snapshot_and_new_decision_keeps_prior_revision(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)

    first = _create_run(service, scenario, identity.id)
    repeated = _create_run(service, scenario, identity.id)
    assert repeated.id == first.id
    assert repeated.reused is True

    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute(
            """INSERT INTO match_decisions (
                match_candidate_id, decision, actor, reason, revision, created_at
            ) VALUES (201, 'hold', 'human', 'fictional later hold', 1, ?)""",
            (_CREATED_AT,),
        )
        connection.commit()

    revised = _create_run(service, scenario, identity.id)

    assert revised.id != first.id
    assert revised.input_fingerprint != first.input_fingerprint
    assert revised.reused is False
    with connect_database(scenario.workspace.db_path) as connection:
        old_item = connection.execute(
            """SELECT resolution_status FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 101""",
            (first.id,),
        ).fetchone()
        new_item = connection.execute(
            """SELECT resolution_status, reason_code FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 101""",
            (revised.id,),
        ).fetchone()
        decision_rows = connection.execute(
            "SELECT decision, actor, reason, revision FROM match_decisions "
            "WHERE match_candidate_id = 201 ORDER BY revision"
        ).fetchall()
    assert tuple(old_item) == ("linked",)
    assert tuple(new_item) == ("held", "active_decision_conflict")
    assert [tuple(row) for row in decision_rows] == [("hold", "human", "fictional later hold", 1)]


def test_wrong_project_parse_set_and_article_run_mapping_are_rejected(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)

    with pytest.raises(InputValidationError, match="match run"):
        service.create_run(
            author_identity_id=identity.id,
            thread_parse_ids=scenario.thread_parse_ids,
            article_parse_ids=(5,),
            selected_match_run_ids=(21,),
            article_coverage="complete",
        )
    with pytest.raises(InputValidationError, match="parse"):
        service.create_run(
            author_identity_id=identity.id,
            thread_parse_ids=(1, 2, 999),
            article_parse_ids=scenario.article_parse_ids,
            selected_match_run_ids=scenario.match_run_ids,
            article_coverage="complete",
        )
    with pytest.raises(InputValidationError, match="candidate parse"):
        service.create_run(
            author_identity_id=identity.id,
            thread_parse_ids=(1, 2),
            article_parse_ids=scenario.article_parse_ids,
            selected_match_run_ids=scenario.match_run_ids,
            article_coverage="complete",
        )
    with connect_database(scenario.workspace.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM classification_runs").fetchone()[0] == 0


def test_identity_is_reused_by_exact_configuration_and_foreign_identity_is_rejected(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    repeated = _create_identity(service)
    assert repeated.id == identity.id
    assert repeated.reused is True
    assert service.list_author_identities().total == 1

    other_workspace = Workspace.init(tmp_path / "other-workspace", "別の架空作品")
    other_identity = ClassificationService(other_workspace).create_author_identity(
        label="Fictional target author",
        trip_aliases=("trip-author",),
        configured_by="user",
        evidence="fictional user-provided trip identity",
    )
    foreign_second_identity = ClassificationService(other_workspace).create_author_identity(
        label="Another fictional author",
        trip_aliases=("trip-other",),
        configured_by="agent",
        evidence="separate fictional identity",
    )
    assert foreign_second_identity.id != other_identity.id
    with pytest.raises(InputValidationError, match="identity"):
        service.create_run(
            author_identity_id=foreign_second_identity.id,
            thread_parse_ids=scenario.thread_parse_ids,
            article_parse_ids=scenario.article_parse_ids,
            selected_match_run_ids=scenario.match_run_ids,
        )


def test_invalid_match_observation_mapping_is_held_with_candidate_reference(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    identity = _create_identity(service)
    invalid_evidence = _evidence([2], [2])
    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute(
            "UPDATE match_candidates SET evidence_json = ? WHERE id = 201",
            (json.dumps(invalid_evidence, sort_keys=True),),
        )
        connection.commit()

    run = _create_run(service, scenario, identity.id)
    with connect_database(scenario.workspace.db_path) as connection:
        item = connection.execute(
            """SELECT resolution_status, reason_code, match_candidate_id
               FROM classification_listed_items
               WHERE classification_run_id = ? AND listed_post_id = 101""",
            (run.id,),
        ).fetchone()
        reference_count = connection.execute(
            """SELECT COUNT(*) FROM classification_listed_candidates AS c
               JOIN classification_listed_items AS li
                 ON li.id = c.classification_listed_item_id
               WHERE li.classification_run_id = ? AND li.listed_post_id = 101""",
            (run.id,),
        ).fetchone()[0]
    assert tuple(item) == ("held", "evidence_reference_invalid", None)
    assert reference_count == 2


def test_classification_accepts_one_thousand_article_and_match_ids(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "large classification limits")
    service = ClassificationService(workspace)
    identity = service.create_author_identity(
        label="fixture author",
        trip_aliases=("fixture-trip",),
        configured_by="user",
        evidence="fixture identity evidence",
    )
    article_ids = tuple(range(1, 1_001))

    with pytest.raises(InputValidationError, match="parse record 1 was not found"):
        service.create_run(
            author_identity_id=identity.id,
            thread_parse_ids=(1,),
            article_parse_ids=article_ids,
            selected_match_run_ids=article_ids,
        )


def test_classification_loads_one_thousand_persisted_articles_under_sqlite_999_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace"
    workspace = Workspace.init(root, "large persisted classification limits")
    artifact = RawStore(root).store(_RAW)
    with connect_database(workspace.db_path) as connection:
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (artifact.sha256, artifact.size_bytes, artifact.relative_path, artifact.created_at),
        )
        fetch_rows = []
        parse_rows = []
        match_rows = []
        for parse_id in range(1, 1_002):
            page_kind = "thread" if parse_id == 1 else "aggregator_article"
            url = f"https://fictional.test/large/{parse_id}"
            fetch_rows.append(
                (
                    parse_id,
                    workspace.project.id,
                    url,
                    _CREATED_AT,
                    artifact.sha256,
                )
            )
            parse_rows.append(
                (
                    parse_id,
                    parse_id,
                    artifact.sha256,
                    url,
                    url,
                    page_kind,
                    f"large-fingerprint-{parse_id}",
                    "succeeded",
                    _CREATED_AT,
                )
            )
            if parse_id > 1:
                match_rows.append(
                    (
                        parse_id - 1,
                        workspace.project.id,
                        parse_id,
                        "large-match-fixture",
                        _CREATED_AT,
                    )
                )
        connection.executemany(
            """INSERT INTO fetch_records (
                id, project_id, source_kind, requested_url, started_at, finished_at,
                http_status, content_type, charset_hint, artifact_sha256, status
            ) VALUES (?, ?, 'http', ?, ?, ?, 200, 'text/html', 'utf-8', ?, 'succeeded')""",
            ((row[0], row[1], row[2], _CREATED_AT, _CREATED_AT, row[4]) for row in fetch_rows),
        )
        connection.executemany(
            """INSERT INTO parse_records (
                id, fetch_id, artifact_sha256, requested_url, final_url, adapter_id,
                adapter_revision, page_kind, title, encoding, encoding_source,
                input_fingerprint, status, record_count, created_at
            ) VALUES (?, ?, ?, ?, ?, 'fixture', '1', ?, '架空fixture', 'utf-8',
                      'http_charset', ?, ?, 0, ?)""",
            (
                (row[0], row[1], row[2], row[3], row[4], row[5], row[8], row[7], row[6])
                for row in parse_rows
            ),
        )
        connection.executemany(
            """INSERT INTO match_runs (
                id, project_id, article_parse_id, candidate_parse_ids_json, rules_revision,
                input_fingerprint, status, summary_json, created_at
            ) VALUES (?, ?, ?, '[1]', 'fixture', ?, 'succeeded', '{}', ?)""",
            ((row[0], row[1], row[2], f"large-match-{row[0]}", row[4]) for row in match_rows),
        )
        connection.commit()

    service = ClassificationService(workspace)
    identity = service.create_author_identity(
        label="fixture author",
        trip_aliases=("fixture-trip",),
        configured_by="user",
        evidence="fixture identity evidence",
    )
    original_connect = getattr(classification_repository, "connect_database")

    @contextmanager
    def connect_with_legacy_sqlite_limit(path: Path) -> Iterator[sqlite3.Connection]:
        with original_connect(path) as connection:
            connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
            yield connection

    monkeypatch.setattr(
        classification_repository, "connect_database", connect_with_legacy_sqlite_limit
    )
    article_ids = tuple(range(2, 1_002))
    run_ids = tuple(range(1, 1_001))

    run = service.create_run(
        author_identity_id=identity.id,
        thread_parse_ids=(1,),
        article_parse_ids=article_ids,
        selected_match_run_ids=run_ids,
        article_coverage="partial",
    )

    assert run.article_coverage == "partial"
    assert len(run.article_matches) == 1_000


def test_shitaraba_cap_alias_requires_exact_name_tripless_provider_and_board_scope(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path / "workspace")
    service = ClassificationService(scenario.workspace)
    with connect_database(scenario.workspace.db_path) as connection:
        connection.execute(
            "UPDATE boards SET provider = 'shitaraba', board_key = 'otaku/12368' WHERE id = 2"
        )
        connection.execute(
            "UPDATE boards SET provider = 'shitaraba', board_key = 'otaku/12973' WHERE id = 1"
        )
        connection.execute(
            "UPDATE post_observations SET name_raw = 'michi★', trip = NULL WHERE id = 4"
        )
        connection.execute(
            "UPDATE post_observations SET name_raw = 'michi★', trip = NULL WHERE id = 3"
        )
        connection.execute(
            "UPDATE post_observations SET name_raw = 'michi★', trip = 'trip-stranger' WHERE id = 5"
        )
        connection.execute(
            "UPDATE post_observations SET name_raw = 'michi☆', trip = NULL WHERE id = 6"
        )
        connection.commit()

    cap_alias = AuthorCapAlias(
        provider="shitaraba",
        board_key="otaku/12973",
        exact_name="michi★",
        evidence="exact tripless cap observation in the revised thread board scope",
    )
    identity = service.create_author_identity(
        label="Fictional target author",
        trip_aliases=("trip-author", "trip-author-old"),
        cap_aliases=(cap_alias,),
        configured_by="user",
        evidence="explicit trip and formal-cap identity configuration",
    )
    run = _create_run(service, scenario, identity.id, coverage="partial")
    posts = service.list_posts(run.id, limit=50).items
    actor_by_post = {post.post_id: post.actor_status for post in posts}

    assert actor_by_post[1] == "target_author"
    assert actor_by_post[2] == "unknown"
    assert actor_by_post[3] == "target_author"
    assert actor_by_post[4] == "other_author"
    assert actor_by_post[5] == "unknown"
    assert run.article_coverage == "partial"


@pytest.mark.parametrize(
    ("cap_alias", "message"),
    [
        (
            AuthorCapAlias(
                provider="2ch",
                board_key="otaku/12973",
                exact_name="michi★",
                evidence="explicit test evidence",
            ),
            "provider",
        ),
        (
            AuthorCapAlias(
                provider="shitaraba",
                board_key="otaku/12973",
                exact_name="michi",
                evidence="explicit test evidence",
            ),
            "formal cap",
        ),
        (
            AuthorCapAlias(
                provider="shitaraba",
                board_key=" ",
                exact_name="michi★",
                evidence="explicit test evidence",
            ),
            "board scope",
        ),
        (
            AuthorCapAlias(
                provider="shitaraba",
                board_key="otaku/12973",
                exact_name="michi★",
                evidence=" ",
            ),
            "evidence",
        ),
    ],
)
def test_cap_alias_rejects_missing_explicit_scope_or_cap_evidence(
    tmp_path: Path, cap_alias: AuthorCapAlias, message: str
) -> None:
    service = ClassificationService(Workspace.init(tmp_path / "workspace", "cap alias boundary"))
    with pytest.raises(InputValidationError, match=message):
        service.create_author_identity(
            label="Fictional target author",
            trip_aliases=("trip-author",),
            cap_aliases=(cap_alias,),
            configured_by="user",
            evidence="explicit test evidence",
        )


def test_classification_rejects_more_than_one_thousand_article_ids(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "classification limit boundary")
    service = ClassificationService(workspace)
    identity = service.create_author_identity(
        label="fixture author",
        trip_aliases=("fixture-trip",),
        configured_by="user",
        evidence="fixture identity evidence",
    )
    article_ids = tuple(range(1, 1_002))

    with pytest.raises(InputValidationError, match="article parse IDs require 1-1000"):
        service.create_run(
            author_identity_id=identity.id,
            thread_parse_ids=(1,),
            article_parse_ids=article_ids,
            selected_match_run_ids=article_ids,
        )
