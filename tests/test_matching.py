from pathlib import Path
from typing import cast

import pytest

import aaarchive.discovery.matching as matching
from aaarchive.discovery.matching import match_posts
from aaarchive.discovery.models import ListedPostInput, MatchCandidateInput, OriginalPostInput
from aaarchive.discovery.service import DiscoveryService
from aaarchive.parsing.service import ParseService
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_ARTICLE_URL = "https://yarucha.blog.fc2.com/blog-entry-456.html"
_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000001/"
_THREAD_URL_2 = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000002/"
_STAMP = "2026-12-02T00:00:00+00:00"


def _parse(workspace: Workspace, url: str, html: str, *, refresh: bool = False) -> int:
    artifact = RawStore(workspace.root).store(html.encode("utf-8"))
    fetch = workspace.record_fetch(
        source_kind="http",
        requested_url=url,
        final_url=url,
        import_name=None,
        started_at=_STAMP,
        finished_at=_STAMP,
        status="succeeded",
        artifact=artifact,
    )
    return ParseService(workspace).parse_fetch(fetch.id, refresh=refresh).record.id


def _article(posts: str) -> str:
    return f'<html><title>Fixture article</title><div class="aa">{posts}</div></html>'


def _thread(posts: str, title: str = "Fixture thread") -> str:
    return f"<html><title>{title}</title>{posts}</html>"


def test_exact_body_and_metadata_produce_a_mechanical_match(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "照合fixture")
    body = "This is a long fictional passage with enough detail to distinguish it."
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article(
            f"""<dt>7 名前: Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>
            <dd>{body}</dd>"""
        ),
    )
    thread_id = _parse(
        workspace,
        _THREAD_URL,
        _thread(
            f"""<dt>7 名前: Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>
            <dd>{body}</dd>"""
        ),
    )

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [thread_id])
    result = service.get_match(run.id)

    assert run.status == "succeeded"
    assert run.summary["matched"] == 1
    assert len(result.candidates.items) == 1
    assert result.candidates.items[0].mechanical_status == "matched"
    assert result.candidates.items[0].evidence["body_exact"] is True
    assert result.candidates.items[0].evidence["uid_match"] is True


def test_short_same_number_and_competing_threads_remain_ambiguous(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "弱い照合fixture")
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article("<dt>12 名前: Writer</dt><dd>Hi.</dd>"),
    )
    first = _parse(
        workspace,
        _THREAD_URL,
        _thread("<dt>12 名前: Other</dt><dd>Hi.</dd>"),
    )
    second = _parse(
        workspace,
        _THREAD_URL_2,
        _thread("<dt>12 名前: Other</dt><dd>Hi.</dd>", "Other thread"),
    )

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [first, second])
    result = service.get_match(run.id)

    assert run.summary["matched"] == 0
    assert run.summary["ambiguous"] == 1
    assert len(result.candidates.items) == 2
    assert {item.mechanical_status for item in result.candidates.items} == {"ambiguous"}
    assert all(item.evidence["body_informative"] is False for item in result.candidates.items)


def test_newline_and_unicode_normalization_is_weak_evidence(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "正規化fixture")
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article("<dt>7 名前: Writer</dt><dd>Café\nbody</dd>"),
    )
    thread_id = _parse(
        workspace,
        _THREAD_URL,
        _thread("<dt>7 名前: Writer</dt><dd>Cafe\u0301\r\nbody</dd>"),
    )

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [thread_id])
    result = service.get_match(run.id)

    assert run.summary["matched"] == 0
    assert result.candidates.items[0].mechanical_status == "ambiguous"
    assert result.candidates.items[0].evidence["body_exact"] is False
    assert result.candidates.items[0].evidence["body_normalized"] is True


def test_metadata_contradiction_is_recorded_even_with_exact_body(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "競合fixture")
    body = "A distinctive fictional passage that should expose contradictory metadata."
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article(f"<dt>7 名前: Writer ◆TripA 2024/01/02 12:00:00 ID:UID7</dt><dd>{body}</dd>"),
    )
    thread_id = _parse(
        workspace,
        _THREAD_URL,
        _thread(f"<dt>8 名前: Writer ◆TripB 2024/01/03 12:00:00 ID:UID8</dt><dd>{body}</dd>"),
    )

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [thread_id])
    result = service.get_match(run.id)

    candidate = result.candidates.items[0]
    assert candidate.mechanical_status == "conflict"
    assert candidate.evidence["conflicts"] == ["number", "trip", "uid", "datetime"]


def test_missing_and_empty_bodies_stay_distinct_in_match_evidence(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "本文状態fixture")
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article("<dt>5 名前: Writer</dt><dd></dd><dt>6 名前: Writer</dt>"),
    )
    thread_id = _parse(
        workspace,
        _THREAD_URL,
        _thread("<dt>5 名前: Writer</dt><dd></dd><dt>6 名前: Writer</dt>"),
    )

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [thread_id])
    result = service.get_match(run.id)

    evidence = {item.evidence["listed_number"]: item.evidence for item in result.candidates.items}
    assert evidence[5]["listed_body_state"] == "empty"
    assert evidence[5]["original_body_state"] == "empty"
    assert evidence[6]["listed_body_state"] == "missing"
    assert evidence[6]["original_body_state"] == "missing"
    assert result.run.summary["matched"] == 0


def test_duplicate_observations_of_one_thread_are_grouped_and_decisions_are_versioned(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "観測履歴fixture")
    body = "One detailed fictional passage whose exact wording is distinctive."
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article(f"<dt>9 Writer ◆TripC 2024/02/03 04:05:06 ID:UID9</dt><dd>{body}</dd>"),
    )
    first = _parse(
        workspace,
        _THREAD_URL,
        _thread(f"<dt>9 Writer ◆TripC 2024/02/03 04:05:06 ID:UID9</dt><dd>{body}</dd>"),
    )
    second = _parse(
        workspace,
        _THREAD_URL,
        _thread(f"<dt>9 Writer ◆TripC 2024/02/03 04:05:06 ID:UID9</dt><dd>{body}</dd>"),
        refresh=True,
    )
    service = DiscoveryService(workspace)

    run = service.match_article(article_id, [first, second])
    result = service.get_match(run.id)

    assert run.summary["matched"] == 1
    assert len(result.candidates.items) == 1
    assert result.candidates.items[0].evidence["observation_ids"] == [1, 2]
    assert result.candidates.items[0].evidence["listed_page_offset"] == 0
    observation_evidence = cast(
        list[dict[str, object]], result.candidates.items[0].evidence["observation_evidence"]
    )
    assert [item["parse_page_offset"] for item in observation_evidence] == [0, 0]
    first_decision = service.decide_match(
        result.candidates.items[0].id, "adopt", actor="agent", reason="Repeated exact evidence"
    )
    second_decision = service.decide_match(
        result.candidates.items[0].id, "hold", actor="human", reason="Review before final selection"
    )
    history = service.get_match(result.run.id)

    assert (first_decision.revision, second_decision.revision) == (1, 2)
    assert [item.revision for item in history.candidates.items[0].decisions] == [1, 2]


def test_candidate_addition_and_rerun_keep_the_previous_decision_history(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "再照合履歴fixture")
    body = "A distinctive passage preserved across two fictional thread candidates."
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article(f"<dt>11 Writer ◆TripE 2024/02/03 04:05:06 ID:UID11</dt><dd>{body}</dd>"),
    )
    first_thread = _parse(
        workspace,
        _THREAD_URL,
        _thread(f"<dt>11 Writer ◆TripE 2024/02/03 04:05:06 ID:UID11</dt><dd>{body}</dd>"),
    )
    service = DiscoveryService(workspace)
    previous_run = service.match_article(article_id, [first_thread])
    previous_candidate = service.get_match(previous_run.id).candidates.items[0]
    decision = service.decide_match(
        previous_candidate.id,
        "adopt",
        actor="human",
        reason="Accepted based on the evidence available at that time",
    )

    second_thread = _parse(
        workspace,
        _THREAD_URL_2,
        _thread(
            f"<dt>11 Writer ◆TripE 2024/02/03 04:05:06 ID:UID11</dt><dd>{body}</dd>",
            "Competing thread",
        ),
    )
    new_run = service.match_article(article_id, [first_thread, second_thread])
    previous_history = service.get_match(previous_run.id)
    new_history = service.get_match(new_run.id)

    assert new_run.id != previous_run.id
    assert new_run.summary["ambiguous"] == 1
    assert previous_history.candidates.items[0].decisions[0].id == decision.id
    assert all(not item.decisions for item in new_history.candidates.items)


def test_partial_article_and_thread_parses_are_used_and_fingerprinted(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "部分照合fixture")
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        _article("<dt>4 Writer ◆TripD 2024/01/02 12:00:00 ID:UID4</dt>"),
    )
    thread_id = _parse(
        workspace,
        _THREAD_URL,
        _thread("<dt>4 Writer ◆TripD 2024/01/02 12:00:00 ID:UID4</dt>"),
    )

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [thread_id])

    assert run.status == "partial"
    assert run.summary["matched"] == 1
    assert run.input_fingerprint


def test_common_trip_does_not_expand_eighty_nine_posts_to_thousand_candidates(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "同一trip大量投稿fixture")
    trip = "SharedAuthorTrip"
    article_posts: list[str] = []
    original_posts: list[str] = []
    for number in range(1, 1001):
        hour, minute = divmod(number - 1, 60)
        datetime_raw = f"2024/01/01(月) {hour:02d}:{minute:02d}:00"
        body = (
            f"Distinctive fictional post number {number} carries enough unique text "
            "to identify this precise original observation."
        )
        markup = (
            f"<dt>{number} 名前: Writer ◆{trip} {datetime_raw} ID:UID{number:04d}</dt>"
            f"<dd>{body}</dd>"
        )
        original_posts.append(markup)
        if number <= 89:
            article_posts.append(markup)

    article_id = _parse(workspace, _ARTICLE_URL, _article("".join(article_posts)))
    thread_id = _parse(workspace, _THREAD_URL, _thread("".join(original_posts)))

    service = DiscoveryService(workspace)
    run = service.match_article(article_id, [thread_id])
    result = service.get_match(run.id, limit=100)

    assert run.rules_revision == "i3-match-3"
    assert run.summary["matched"] == 89
    assert run.summary["candidate_group_count"] == 89
    assert result.candidates.total == 89
    assert all(item.mechanical_status == "matched" for item in result.candidates.items)


def test_single_trip_uid_or_datetime_match_is_only_a_search_hint() -> None:
    listed = ListedPostInput(
        1,
        1,
        10,
        "SharedTrip",
        "UID10",
        "2024/01/01 10:00:00",
        "listed body is deliberately different from every original post",
        "present",
    )
    originals = (
        OriginalPostInput(
            11,
            1,
            None,
            1,
            "shitaraba",
            "board",
            "thread",
            11,
            11,
            "SharedTrip",
            "OTHER11",
            "2024/01/01 11:00:00",
            "different body eleven",
            "present",
        ),
        OriginalPostInput(
            12,
            1,
            None,
            1,
            "shitaraba",
            "board",
            "thread",
            12,
            12,
            "OtherTrip",
            "UID10",
            "2024/01/01 12:00:00",
            "different body twelve",
            "present",
        ),
        OriginalPostInput(
            13,
            1,
            None,
            1,
            "shitaraba",
            "board",
            "thread",
            13,
            13,
            "OtherTrip",
            "OTHER13",
            "2024/01/01 10:00:00",
            "different body thirteen",
            "present",
        ),
    )

    candidates, summary = match_posts((listed,), originals)

    assert summary["candidate_group_count"] == 0
    assert candidates[0].mechanical_status == "unmatched"
    assert candidates[0].evidence["candidate_count"] == 0


def test_trip_uid_alone_is_filtered_but_datetime_trip_conflict_is_retained() -> None:
    listed_posts = (
        ListedPostInput(
            1,
            1,
            10,
            "SharedTrip",
            "SharedUID",
            "2024/01/01 10:00:00",
            "listed passage for post ten",
            "present",
        ),
        ListedPostInput(
            2,
            2,
            20,
            "DateTrip",
            None,
            "2024/01/01 12:00:00",
            "listed passage for post twenty",
            "present",
        ),
    )
    common_trip_uid_posts = tuple(
        OriginalPostInput(
            11 + index,
            1,
            None,
            1,
            "shitaraba",
            "board",
            "thread",
            index + 1,
            1001 + index,
            "SharedTrip",
            "SharedUID",
            f"2024/01/01 {index // 60:02d}:{index % 60:02d}:00",
            f"different fictional original passage {index}",
            "present",
        )
        for index in range(100)
    )
    original_posts = common_trip_uid_posts + (
        OriginalPostInput(
            111,
            1,
            None,
            1,
            "shitaraba",
            "board",
            "thread",
            101,
            21,
            "DateTrip",
            None,
            "2024/01/01 12:00:00",
            "different original passage for post twenty one",
            "present",
        ),
    )

    candidates, summary = match_posts(listed_posts, original_posts)

    assert summary["candidate_group_count"] == 1
    by_listed_post = {item.listed_post_id: item for item in candidates}
    assert by_listed_post[1].mechanical_status == "unmatched"
    assert by_listed_post[1].evidence["candidate_count"] == 0
    assert by_listed_post[2].mechanical_status == "conflict"
    assert by_listed_post[2].evidence["conflicts"] == ["number"]


def test_matching_index_compares_only_candidate_groups_and_keeps_body_conflicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = ListedPostInput(
        1,
        1,
        2,
        "TripA",
        "UID2",
        "2024/01/01(月) 12:00:00",
        "A distinctive fictional passage with enough text for exact comparison.",
        "present",
    )
    originals = tuple(
        OriginalPostInput(
            index,
            1,
            None,
            1,
            "shitaraba",
            "board",
            "thread",
            index,
            index + 100,
            f"Trip{index}",
            f"UID{index}",
            f"2024/01/01(月) 12:{index % 60:02d}:00",
            f"unrelated fictional original post {index:04d}",
            "present",
        )
        for index in range(2, 1002)
    ) + (
        OriginalPostInput(
            2000,
            2,
            None,
            2,
            "shitaraba",
            "board",
            "other-thread",
            1,
            5000,
            "OtherTrip",
            "OTHER",
            "2024/01/02(火) 12:00:00",
            listed.body,
            "present",
        ),
    )
    comparison_count = 0
    original_compare = matching._compare

    def counted_compare(
        listed_post: ListedPostInput,
        original_post: OriginalPostInput,
        *_prepared: object,
        **_prepared_keywords: object,
    ) -> dict[str, object]:
        nonlocal comparison_count
        comparison_count += 1
        return original_compare(listed_post, original_post)

    monkeypatch.setattr(matching, "_compare", counted_compare)
    candidates, summary = matching.match_posts((listed,), originals)

    assert comparison_count == 1
    assert summary["candidate_group_count"] == 1
    assert candidates[0].mechanical_status == "conflict"
    assert candidates[0].evidence["conflicts"] == ["number", "trip", "uid", "datetime"]


def test_indexed_match_posts_is_equivalent_to_brute_force_reference() -> None:
    listed_posts = tuple(
        ListedPostInput(
            index,
            index,
            (None, 1, 2, 4)[index % 4],
            (None, "TripA", "TripB")[index % 3],
            (None, "UID1", "UID2")[index % 3],
            (None, "2024/01/01(月) 12:00:00", "2024/01/02(火) 12:00:00")[index % 3],
            (
                "A distinctive fictional passage with enough detail for a match.",
                "Cafe\u0301\r\ncontinued fictional passage with enough detail.",
                "short",
                "",
                "   ",
            )[index % 5],
            ("present", "empty", "missing", "deleted")[index % 4],
        )
        for index in range(1, 13)
    )
    originals = tuple(
        OriginalPostInput(
            index,
            index % 4 + 1,
            (None, 9, 10)[index % 3],
            index % 7 + 1,
            "shitaraba",
            "board",
            None if index % 5 == 0 else f"thread-{index % 3}",
            index,
            (None, 1, 2, 3, 4)[index % 5],
            (None, "TripA", "TripB")[index % 3],
            (None, "UID1", "UID2")[index % 3],
            (None, "2024/01/01(月) 12:00:00", "2024/01/03(水) 12:00:00")[index % 3],
            (
                "A distinctive fictional passage with enough detail for a match.",
                "Café\ncontinued fictional passage with enough detail.",
                "short",
                "",
                "   ",
            )[index % 5],
            ("present", "empty", "missing", "deleted")[index % 4],
        )
        for index in range(1, 81)
    ) + (
        OriginalPostInput(
            100,
            10,
            None,
            4,
            "shitaraba",
            "board",
            "thread-0",
            100,
            1,
            "TripA",
            "UID1",
            "2024/01/01(月) 12:00:00",
            "A distinctive fictional passage with enough detail for a match.",
            "present",
        ),
    )

    actual = match_posts(listed_posts, originals)
    expected = _brute_force_match_posts(listed_posts, originals)

    assert actual == expected


def _brute_force_match_posts(
    listed_posts: tuple[ListedPostInput, ...],
    original_posts: tuple[OriginalPostInput, ...],
) -> tuple[tuple[MatchCandidateInput, ...], dict[str, object]]:
    grouped: dict[tuple[object, ...], list[OriginalPostInput]] = {}
    for original in original_posts:
        grouped.setdefault(matching._post_group_key(original), []).append(original)
    outputs: list[MatchCandidateInput] = []
    counts = {"matched": 0, "ambiguous": 0, "unmatched": 0, "conflict": 0}
    candidate_group_total = 0
    for listed in listed_posts:
        matches: list[
            tuple[tuple[object, ...], list[OriginalPostInput], list[dict[str, object]]]
        ] = []
        for key, observations in grouped.items():
            evidence_rows = [matching._compare(listed, observation) for observation in observations]
            if any(matching._has_evidence(evidence) for evidence in evidence_rows):
                matches.append((key, observations, evidence_rows))
        if not matches:
            counts["unmatched"] += 1
            outputs.append(
                MatchCandidateInput(
                    listed.id,
                    None,
                    "unmatched",
                    {
                        "listed_number": listed.number,
                        "listed_body_state": listed.body_state,
                        "candidate_count": 0,
                        "observation_ids": [],
                    },
                )
            )
            continue
        candidate_group_total += len(matches)
        qualified = [
            index
            for index, (_, _, evidence_rows) in enumerate(matches)
            if any(matching._qualifies(evidence) for evidence in evidence_rows)
        ]
        statuses = [
            "conflict"
            if any(matching._has_conflict(evidence) for evidence in evidence_rows)
            and not any(
                matching._qualifies(evidence) and not matching._has_conflict(evidence)
                for evidence in evidence_rows
            )
            else "ambiguous"
            for _, _, evidence_rows in matches
        ]
        if len(qualified) == 1:
            statuses[qualified[0]] = "matched"
        elif len(qualified) > 1:
            for index in qualified:
                statuses[index] = "ambiguous"
        if "matched" in statuses:
            counts["matched"] += 1
        elif "ambiguous" in statuses:
            counts["ambiguous"] += 1
        elif "conflict" in statuses:
            counts["conflict"] += 1
        else:
            counts["unmatched"] += 1
        for (_, observations, evidence_rows), status in zip(matches, statuses, strict=True):
            ranked = sorted(
                zip(observations, evidence_rows, strict=True),
                key=lambda pair: matching._observation_rank(pair[0], pair[1]),
                reverse=True,
            )
            representative = ranked[0][0]
            evidence = dict(ranked[0][1])
            evidence["candidate_count"] = len(matches)
            evidence["observation_ids"] = sorted({item.id for item in observations})
            evidence["parse_ids"] = sorted({item.parse_id for item in observations})
            evidence["observation_evidence"] = [
                {
                    "observation_id": item.id,
                    "parse_id": item.parse_id,
                    "ordinal": item.ordinal,
                    "parse_page_offset": max(item.ordinal - 1, 0),
                    "conflicts": compared["conflicts"],
                    "body_state": compared["original_body_state"],
                }
                for item, compared in ranked
            ]
            outputs.append(MatchCandidateInput(listed.id, representative.id, status, evidence))
    summary: dict[str, object] = {
        "listed_post_count": len(listed_posts),
        "candidate_group_count": candidate_group_total,
        **counts,
        "rules_revision": matching.MATCH_RULES_REVISION,
    }
    return tuple(outputs), summary
