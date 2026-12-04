from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from aaarchive.discovery.bulk_matching import (
    CandidateEvaluation,
    DateRangeReport,
    MatchArticlesItem,
    MatchArticlesReport,
    ParseDateObservations,
    _parse_supported_datetime,
    select_match_candidates,
)
from aaarchive.discovery.models import MatchRun, ParseFingerprint
from aaarchive.discovery.service import DiscoveryService
from aaarchive.errors import InputValidationError
from aaarchive.parsing.service import ParseService
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_ARTICLE_URL = "https://yarucha.blog.fc2.com/blog-entry-991.html"
_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000991/"
_THREAD_URL_2 = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000992/"
_STAMP = "2026-12-04T00:00:00+00:00"


def _date_input(
    parse_id: int,
    values: tuple[str | None, ...],
    *,
    kind: str = "thread",
    status: str = "succeeded",
) -> ParseDateObservations:
    return ParseDateObservations(
        parse_id,
        ParseFingerprint(parse_id, kind, status, f"fingerprint-{parse_id}"),
        values,
    )


def test_supported_date_format_is_strict_and_checks_weekday() -> None:
    assert _parse_supported_datetime("2019/12/28(土) 20:15:16") is not None
    assert _parse_supported_datetime("2019/12/28(日) 20:15:16") is None
    assert _parse_supported_datetime("2019-12-28 20:15:16") is None
    assert _parse_supported_datetime("2019/12/28(土) 20:15") is None
    assert _parse_supported_datetime(None) is None


def test_candidate_selection_uses_complete_observed_ranges_and_keeps_unknown_threads() -> None:
    article = _date_input(
        109,
        ("2019/12/28(土) 20:15:16", "2019/12/28(土) 20:20:16"),
        kind="aggregator_article",
    )
    selection = select_match_candidates(
        article,
        (
            _date_input(148, ("2015/03/08(日) 21:39:35", "2017/01/01(日) 09:00:00")),
            _date_input(150, ("2019/12/28(土) 20:15:16", "2022/03/05(土) 03:26:20")),
            _date_input(151, ("2018/01/01(月) 00:00:00", None)),
            _date_input(152, ("2019/12/28(土) 20:16:00",), kind="aggregator_index"),
            ParseDateObservations(153, None, ()),
        ),
    )

    assert selection.hold_reason is None
    assert selection.eligible_candidate_parse_ids == (150, 151)
    assert selection.selected_candidate_parse_ids == (150, 151)
    assert [
        (item.parse_id, item.decision, item.reason) for item in selection.candidate_evaluations
    ] == [
        (148, "excluded", "observed_date_ranges_do_not_overlap"),
        (150, "selected", "observed_date_ranges_overlap"),
        (151, "selected", "thread_datetime_missing_conservative_include"),
        (152, "excluded", "parse_kind_not_thread"),
        (153, "excluded", "thread_parse_not_found"),
    ]


def test_incomplete_article_and_more_than_twenty_candidates_are_held() -> None:
    incomplete_article = _date_input(
        109,
        ("2019/12/28(土) 20:15:16", "not a supported date"),
        kind="aggregator_article",
    )
    held_article = select_match_candidates(incomplete_article, ())
    assert held_article.hold_reason == "article_datetime_unparseable"
    assert held_article.selected_candidate_parse_ids == ()
    assert held_article.article_date_range.unparseable_count == 1
    assert held_article.candidate_evaluations == ()

    missing_article = _date_input(109, (None,), kind="aggregator_article")
    held_missing_article = select_match_candidates(missing_article, ())
    assert held_missing_article.hold_reason == "article_datetime_missing"
    assert held_missing_article.article_date_range.missing_count == 1

    complete_article = _date_input(109, ("2019/12/28(土) 20:15:16",), kind="aggregator_article")
    empty_pool = select_match_candidates(complete_article, ())
    assert empty_pool.hold_reason == "empty_thread_parse_pool"
    many_threads = tuple(
        _date_input(
            parse_id,
            ("2019/12/28(土) 20:15:16",),
        )
        for parse_id in range(1, 22)
    )
    held_candidates = select_match_candidates(complete_article, many_threads)
    assert held_candidates.hold_reason == "candidate_limit_exceeded"
    assert len(held_candidates.eligible_candidate_parse_ids) == 21
    assert held_candidates.selected_candidate_parse_ids == ()
    assert all(item.decision == "eligible" for item in held_candidates.candidate_evaluations)
    assert held_candidates.eligible_candidate_parse_ids == tuple(range(1, 22))


def _parse(workspace: Workspace, url: str, html: str) -> int:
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
    return ParseService(workspace).parse_fetch(fetch.id).record.id


def test_service_bulk_match_runs_per_article_and_reuses_successful_runs(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "一括照合fixture")
    article_id = _parse(
        workspace,
        _ARTICLE_URL,
        """<html><title>Fixture</title><div class="aa">
        <dt>7 Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>
        <dd>A distinctive fictional passage long enough to match the original.</dd>
        </div></html>""",
    )
    matching_thread_id = _parse(
        workspace,
        _THREAD_URL,
        """<html><title>Matching fixture</title>
        <dt>7 Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>
        <dd>A distinctive fictional passage long enough to match the original.</dd>
        </html>""",
    )
    distant_thread_id = _parse(
        workspace,
        _THREAD_URL_2,
        """<html><title>Distant fixture</title>
        <dt>7 Writer ◆TripA 2018/01/02(火) 12:00:00 ID:UID7</dt>
        <dd>A different fictional passage that should not match the article.</dd>
        </html>""",
    )

    service = DiscoveryService(workspace)
    first = service.match_articles((999, article_id), (matching_thread_id, distant_thread_id))
    second = service.match_articles((article_id,), (matching_thread_id, distant_thread_id))

    assert [item.status for item in first.items] == ["held", "run_available"]
    assert first.items[0].hold_reason == "article_parse_not_found"
    assert first.items[1].selected_candidate_parse_ids == (matching_thread_id,)
    assert first.items[1].summary is not None
    assert first.items[1].summary["matched"] == 1
    assert first.items[1].match_run_id is not None
    assert first.items[1].run_reused is False
    assert second.items[0].status == "run_available"
    assert second.items[0].run_reused is True
    assert second.items[0].match_run_id == first.items[1].match_run_id


def test_service_bulk_continues_after_an_article_match_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "一括失敗継続fixture")
    article_html = """<html><title>Fixture</title><div class="aa">
    <dt>7 Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>
    <dd>A distinctive fictional passage long enough to match the original.</dd>
    </div></html>"""
    first_article = _parse(workspace, _ARTICLE_URL, article_html)
    second_article = _parse(
        workspace, "https://yarucha.blog.fc2.com/blog-entry-992.html", article_html
    )
    thread_id = _parse(
        workspace,
        _THREAD_URL,
        """<html><title>Matching fixture</title>
        <dt>7 Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>
        <dd>A distinctive fictional passage long enough to match the original.</dd>
        </html>""",
    )
    service = DiscoveryService(workspace)
    original_match = service.match_article

    def fail_first(
        article_parse_id: int, candidate_parse_ids: list[int] | tuple[int, ...]
    ) -> MatchRun:
        if article_parse_id == first_article:
            raise RuntimeError("fixture failure")
        return original_match(article_parse_id, candidate_parse_ids)

    monkeypatch.setattr(service, "match_article", fail_first)
    report = service.match_articles((first_article, second_article), (thread_id,))

    assert [item.status for item in report.items] == ["failed", "run_available"]
    assert report.items[0].failure_type == "RuntimeError"
    assert report.items[0].failure_reason == "match_article_failed"
    assert report.items[1].match_run_id is not None
    assert service.get_match(report.items[1].match_run_id) is not None


def test_service_bulk_rejects_requests_over_declared_input_limits(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "一括上限fixture")
    service = DiscoveryService(workspace)

    with pytest.raises(InputValidationError, match="1 to 10"):
        service.match_articles((), ())
    with pytest.raises(InputValidationError, match="1 to 10"):
        service.match_articles(tuple(range(1, 12)), ())
    with pytest.raises(InputValidationError, match="at most 50"):
        service.match_articles((1,), tuple(range(1, 52)))


def test_ten_article_fifty_thread_selection_report_fits_mcp_response_limit() -> None:
    article_ids = tuple(range(100, 110))
    thread_ids = tuple(range(1, 51))
    evaluations = tuple(
        CandidateEvaluation(parse_id, "eligible", "observed_date_ranges_overlap")
        for parse_id in thread_ids
    )
    date_range = DateRangeReport(
        "2019-12-28T20:15:16",
        "2019-12-28T20:15:16",
        1,
        1,
        0,
        0,
        True,
    )
    items = tuple(
        MatchArticlesItem(
            article_id,
            "held",
            "candidate_limit_exceeded",
            None,
            None,
            date_range,
            thread_ids,
            (),
            evaluations,
            None,
            None,
            None,
            None,
        )
        for article_id in article_ids
    )
    report = MatchArticlesReport(thread_ids, items)

    serialized = json.dumps(asdict(report), ensure_ascii=False, separators=(",", ":"))
    assert len(serialized.encode("utf-8")) < 60 * 1024
