"""日付観測に基づく、明示指定された照合バッチの候補選択。"""

import re
from dataclasses import dataclass
from datetime import datetime

from aaarchive.discovery.models import ParseFingerprint

MAX_BULK_ARTICLE_PARSE_IDS = 10
MAX_THREAD_PARSE_POOL_IDS = 50
MAX_MATCH_CANDIDATE_PARSE_IDS = 20
_WEEKDAYS = "月火水木金土日"
_SUPPORTED_DATE = re.compile(
    r"^([0-9]{4})/([0-9]{2})/([0-9]{2})\(([月火水木金土日])\) "
    r"([0-9]{2}):([0-9]{2}):([0-9]{2})$"
)


@dataclass(frozen=True)
class ParseDateObservations:
    parse_id: int
    parse: ParseFingerprint | None
    datetime_values: tuple[str | None, ...]


@dataclass(frozen=True)
class DateRangeReport:
    start: str | None
    end: str | None
    observed_count: int
    parseable_count: int
    missing_count: int
    unparseable_count: int
    complete: bool


@dataclass(frozen=True)
class CandidateEvaluation:
    parse_id: int
    decision: str
    reason: str


@dataclass(frozen=True)
class CandidateSelection:
    article_date_range: DateRangeReport
    eligible_candidate_parse_ids: tuple[int, ...]
    selected_candidate_parse_ids: tuple[int, ...]
    candidate_evaluations: tuple[CandidateEvaluation, ...]
    hold_reason: str | None


@dataclass(frozen=True)
class MatchArticlesItem:
    article_parse_id: int
    status: str
    hold_reason: str | None
    failure_type: str | None
    failure_reason: str | None
    article_date_range: DateRangeReport
    eligible_candidate_parse_ids: tuple[int, ...]
    selected_candidate_parse_ids: tuple[int, ...]
    candidate_evaluations: tuple[CandidateEvaluation, ...]
    match_run_id: int | None
    run_reused: bool | None
    run_status: str | None
    summary: dict[str, object] | None


@dataclass(frozen=True)
class MatchArticlesReport:
    thread_pool_parse_ids: tuple[int, ...]
    items: tuple[MatchArticlesItem, ...]


@dataclass(frozen=True)
class _ObservedDateRange:
    start: datetime | None
    end: datetime | None
    report: DateRangeReport


def _parse_supported_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    match = _SUPPORTED_DATE.fullmatch(value)
    if match is None:
        return None
    year, month, day, weekday, hour, minute, second = match.groups()
    try:
        parsed = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second))
    except ValueError:
        return None
    if parsed.weekday() != _WEEKDAYS.index(weekday):
        return None
    return parsed


def _date_range(values: tuple[str | None, ...]) -> _ObservedDateRange:
    parsed_values: list[datetime] = []
    missing_count = 0
    unparseable_count = 0
    for value in values:
        if value is None or value == "":
            missing_count += 1
            continue
        parsed = _parse_supported_datetime(value)
        if parsed is None:
            unparseable_count += 1
        else:
            parsed_values.append(parsed)
    start = min(parsed_values) if parsed_values else None
    end = max(parsed_values) if parsed_values else None
    complete = bool(values) and missing_count == 0 and unparseable_count == 0
    report = DateRangeReport(
        start=None if start is None else start.isoformat(timespec="seconds"),
        end=None if end is None else end.isoformat(timespec="seconds"),
        observed_count=len(values),
        parseable_count=len(parsed_values),
        missing_count=missing_count,
        unparseable_count=unparseable_count,
        complete=complete,
    )
    return _ObservedDateRange(start, end, report)


def select_match_candidates(
    article: ParseDateObservations,
    thread_pool: tuple[ParseDateObservations, ...],
) -> CandidateSelection:
    """全投稿日時の範囲が重なるthread parseだけを選び、判断理由も返す。"""
    article_range = _date_range(article.datetime_values)
    article_hold = _article_hold_reason(article, article_range)
    if article_hold is not None:
        blocked_evaluations = tuple(
            CandidateEvaluation(item.parse_id, "not_evaluated", article_hold)
            for item in thread_pool
        )
        return CandidateSelection(article_range.report, (), (), blocked_evaluations, article_hold)

    assert article_range.start is not None and article_range.end is not None
    evaluations: list[CandidateEvaluation] = []
    eligible_ids: list[int] = []
    for thread in thread_pool:
        parse_reason = _thread_parse_exclusion_reason(thread)
        if parse_reason is not None:
            evaluations.append(CandidateEvaluation(thread.parse_id, "excluded", parse_reason))
            continue
        thread_range = _date_range(thread.datetime_values)
        if not thread_range.report.parseable_count:
            eligible_ids.append(thread.parse_id)
            evaluations.append(
                CandidateEvaluation(
                    thread.parse_id,
                    "eligible",
                    _thread_datetime_incomplete_reason(thread_range.report),
                )
            )
            continue
        if not thread_range.report.complete:
            eligible_ids.append(thread.parse_id)
            evaluations.append(
                CandidateEvaluation(
                    thread.parse_id,
                    "eligible",
                    _thread_datetime_incomplete_reason(thread_range.report),
                )
            )
            continue
        assert thread_range.start is not None and thread_range.end is not None
        if thread_range.start <= article_range.end and article_range.start <= thread_range.end:
            eligible_ids.append(thread.parse_id)
            evaluations.append(
                CandidateEvaluation(thread.parse_id, "eligible", "observed_date_ranges_overlap")
            )
        else:
            evaluations.append(
                CandidateEvaluation(
                    thread.parse_id,
                    "excluded",
                    "observed_date_ranges_do_not_overlap",
                )
            )

    if len(eligible_ids) > MAX_MATCH_CANDIDATE_PARSE_IDS:
        return CandidateSelection(
            article_range.report,
            tuple(eligible_ids),
            (),
            tuple(evaluations),
            "candidate_limit_exceeded",
        )
    if not eligible_ids:
        hold_reason = "no_overlapping_thread_parses"
        if not thread_pool:
            hold_reason = "empty_thread_parse_pool"
        return CandidateSelection(article_range.report, (), (), tuple(evaluations), hold_reason)
    selected_set = set(eligible_ids)
    selected_evaluations = tuple(
        CandidateEvaluation(item.parse_id, "selected", item.reason)
        if item.parse_id in selected_set and item.decision == "eligible"
        else item
        for item in evaluations
    )
    return CandidateSelection(
        article_range.report,
        tuple(eligible_ids),
        tuple(eligible_ids),
        selected_evaluations,
        None,
    )


def _article_hold_reason(
    article: ParseDateObservations, date_range: _ObservedDateRange
) -> str | None:
    if article.parse is None:
        return "article_parse_not_found"
    if article.parse.page_kind != "aggregator_article":
        return "article_parse_kind_not_article"
    if article.parse.status not in {"succeeded", "partial"}:
        return "article_parse_status_unavailable"
    if not article.datetime_values:
        return "article_datetime_unavailable"
    if not date_range.report.complete:
        if date_range.report.missing_count and date_range.report.unparseable_count:
            return "article_datetime_missing_and_unparseable"
        if date_range.report.missing_count:
            return "article_datetime_missing"
        return "article_datetime_unparseable"
    return None


def _thread_parse_exclusion_reason(thread: ParseDateObservations) -> str | None:
    if thread.parse is None:
        return "thread_parse_not_found"
    if thread.parse.page_kind != "thread":
        return "parse_kind_not_thread"
    if thread.parse.status not in {"succeeded", "partial"}:
        return "thread_parse_status_unavailable"
    return None


def _thread_datetime_incomplete_reason(date_range: DateRangeReport) -> str:
    if date_range.observed_count == 0:
        return "thread_datetime_unavailable_conservative_include"
    if date_range.missing_count and date_range.unparseable_count:
        return "thread_datetime_missing_and_unparseable_conservative_include"
    if date_range.missing_count:
        return "thread_datetime_missing_conservative_include"
    return "thread_datetime_unparseable_conservative_include"
