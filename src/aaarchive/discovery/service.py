"""発見・検索・照合をCLI/MCPから利用するアプリケーションサービス。"""

import hashlib
import json
from typing import Literal

from aaarchive.discovery.bulk_matching import (
    MAX_BULK_ARTICLE_PARSE_IDS,
    MAX_MATCH_CANDIDATE_PARSE_IDS,
    MAX_THREAD_PARSE_POOL_IDS,
    MatchArticlesItem,
    MatchArticlesReport,
    select_match_candidates,
)
from aaarchive.discovery.identity import normalize_candidate_url
from aaarchive.discovery.matching import MATCH_RULES_REVISION, match_posts
from aaarchive.discovery.models import (
    DiscoveryCandidate,
    DiscoveryStatus,
    MatchDecision,
    MatchResult,
    MatchRun,
    PostSearchHit,
    SearchPage,
    ThreadSearchHit,
)
from aaarchive.discovery.repository import DiscoveryRepository
from aaarchive.errors import InputValidationError
from aaarchive.urls import normalize_http_url
from aaarchive.workspace import Workspace

CandidateStatus = Literal[
    "candidate", "acquired", "parsed", "adopted", "rejected", "hold", "acquire_failed"
]
CandidateActor = Literal["agent", "human", "system"]
Decision = Literal["adopt", "reject", "hold"]
DecisionActor = Literal["agent", "human"]
PostScope = Literal["all", "original", "listed"]
MechanicalStatus = Literal["matched", "ambiguous", "conflict", "unmatched"]


class DiscoveryService:
    """I2の保存済み観測を検索し、候補/照合履歴を追記する。"""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.repository = DiscoveryRepository(workspace)

    def search_threads(
        self,
        *,
        title_contains: str | None = None,
        board_key_contains: str | None = None,
        thread_key_contains: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> SearchPage[ThreadSearchHit]:
        self._validate_page(limit, offset)
        return self.repository.search_threads(
            title_contains=_optional_filter(title_contains),
            board_key_contains=_optional_filter(board_key_contains),
            thread_key_contains=_optional_filter(thread_key_contains),
            limit=limit,
            offset=offset,
        )

    def search_posts(
        self,
        *,
        scope: PostScope = "all",
        parse_id: int | None = None,
        number: int | None = None,
        trip_contains: str | None = None,
        uid_contains: str | None = None,
        datetime_contains: str | None = None,
        body_contains: str | None = None,
        title_contains: str | None = None,
        board_key_contains: str | None = None,
        thread_key_contains: str | None = None,
        limit: int = 50,
        offset: int = 0,
        sample_chars: int = 160,
    ) -> SearchPage[PostSearchHit]:
        self._validate_page(limit, offset)
        if sample_chars < 0 or sample_chars > 512:
            raise InputValidationError("sample_chars must be between 0 and 512")
        if number is not None and number < 0:
            raise InputValidationError("post number must not be negative")
        if parse_id is not None and parse_id < 1:
            raise InputValidationError("parse_id must be positive")
        return self.repository.search_posts(
            scope=scope,
            parse_id=parse_id,
            number=number,
            trip_contains=_optional_filter(trip_contains),
            uid_contains=_optional_filter(uid_contains),
            datetime_contains=_optional_filter(datetime_contains),
            body_contains=_optional_filter(body_contains),
            title_contains=_optional_filter(title_contains),
            board_key_contains=_optional_filter(board_key_contains),
            thread_key_contains=_optional_filter(thread_key_contains),
            limit=limit,
            offset=offset,
            sample_chars=sample_chars,
        )

    def add_candidate(
        self,
        url: str,
        reason: str,
        *,
        source_parse_id: int | None = None,
        listed_post_id: int | None = None,
        post_observation_id: int | None = None,
        reference_url: str | None = None,
        created_by: CandidateActor = "agent",
    ) -> DiscoveryCandidate:
        cleaned_reason = reason.strip()
        if not cleaned_reason:
            raise InputValidationError("candidate reason must not be empty")
        if len(cleaned_reason) > 2_000:
            raise InputValidationError("candidate reason must not exceed 2000 characters")
        if created_by not in {"agent", "human", "system"}:
            raise InputValidationError(f"unsupported candidate evidence actor: {created_by}")
        normalized_url, identity = normalize_candidate_url(url)
        normalized_reference = None if reference_url is None else normalize_http_url(reference_url)
        if (
            source_parse_id is None
            and listed_post_id is None
            and post_observation_id is None
            and normalized_reference is None
        ):
            normalized_reference = normalized_url
        return self.repository.add_candidate(
            url=normalized_url,
            provider=None if identity is None else identity.provider,
            board_key=None if identity is None else identity.board_key,
            thread_key=None if identity is None else identity.thread_key,
            reason=cleaned_reason,
            source_parse_id=source_parse_id,
            listed_post_id=listed_post_id,
            post_observation_id=post_observation_id,
            reference_url=normalized_reference,
            created_by=created_by,
        )

    def list_candidates(
        self,
        *,
        status: CandidateStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> SearchPage[DiscoveryCandidate]:
        self._validate_page(limit, offset)
        if status is not None and status not in {
            "candidate",
            "acquired",
            "parsed",
            "adopted",
            "rejected",
            "hold",
            "acquire_failed",
        }:
            raise InputValidationError(f"unsupported candidate status: {status}")
        return self.repository.list_candidates(status=status, limit=limit, offset=offset)

    def match_article(
        self, article_parse_id: int, candidate_parse_ids: list[int] | tuple[int, ...]
    ) -> MatchRun:
        if article_parse_id < 1:
            raise InputValidationError("article_parse_id must be positive")
        if len(candidate_parse_ids) > MAX_MATCH_CANDIDATE_PARSE_IDS:
            raise InputValidationError(
                "at most "
                f"{MAX_MATCH_CANDIDATE_PARSE_IDS} candidate thread parses can be matched at once"
            )
        if any(parse_id < 1 for parse_id in candidate_parse_ids):
            raise InputValidationError("candidate parse IDs must be positive")
        unique_ids = tuple(sorted(set(candidate_parse_ids)))
        context = self.repository.match_context(article_parse_id, unique_ids)
        candidates, summary = match_posts(context.listed_posts, context.original_posts)
        partial_ids = [
            parse.id
            for parse in (context.article, *context.thread_parses)
            if parse.status == "partial"
        ]
        run_status = "partial" if partial_ids else "succeeded"
        summary.update(
            {
                "article_parse_id": article_parse_id,
                "candidate_parse_ids": list(unique_ids),
                "partial_parse_ids": partial_ids,
            }
        )
        fingerprint = _match_input_fingerprint(
            article_parse_id,
            context.article.input_fingerprint,
            tuple((parse.id, parse.input_fingerprint) for parse in context.thread_parses),
        )
        run, _reused = self.repository.save_match_run(
            article_parse_id=article_parse_id,
            candidate_parse_ids=unique_ids,
            rules_revision=MATCH_RULES_REVISION,
            input_fingerprint=fingerprint,
            status=run_status,
            summary=summary,
            candidates=candidates,
        )
        return run

    def match_articles(
        self,
        article_parse_ids: tuple[int, ...] | list[int],
        thread_parse_ids: tuple[int, ...] | list[int],
    ) -> MatchArticlesReport:
        """日時範囲で候補threadを選び、既存の1記事照合を順番に実行する。"""
        if not article_parse_ids or len(article_parse_ids) > MAX_BULK_ARTICLE_PARSE_IDS:
            raise InputValidationError(
                f"article_parse_ids must contain 1 to {MAX_BULK_ARTICLE_PARSE_IDS} IDs"
            )
        if len(thread_parse_ids) > MAX_THREAD_PARSE_POOL_IDS:
            raise InputValidationError(
                f"thread_parse_ids must contain at most {MAX_THREAD_PARSE_POOL_IDS} IDs"
            )
        if any(parse_id < 1 for parse_id in (*article_parse_ids, *thread_parse_ids)):
            raise InputValidationError("parse IDs must be positive")
        if len(set(article_parse_ids)) != len(article_parse_ids):
            raise InputValidationError("article_parse_ids must not contain duplicates")
        if len(set(thread_parse_ids)) != len(thread_parse_ids):
            raise InputValidationError("thread_parse_ids must not contain duplicates")

        article_inputs, thread_inputs = self.repository.match_date_observations(
            tuple(article_parse_ids), tuple(thread_parse_ids)
        )
        results: list[MatchArticlesItem] = []
        for article_input in article_inputs:
            selection = select_match_candidates(article_input, thread_inputs)
            if selection.hold_reason is not None:
                results.append(
                    MatchArticlesItem(
                        article_input.parse_id,
                        "held",
                        selection.hold_reason,
                        None,
                        None,
                        selection.article_date_range,
                        selection.eligible_candidate_parse_ids,
                        selection.selected_candidate_parse_ids,
                        selection.candidate_evaluations,
                        None,
                        None,
                        None,
                        None,
                    )
                )
                continue
            try:
                run = self.match_article(
                    article_input.parse_id, selection.selected_candidate_parse_ids
                )
            except InputValidationError as error:
                results.append(
                    MatchArticlesItem(
                        article_input.parse_id,
                        "failed",
                        None,
                        type(error).__name__,
                        "match_article_rejected_selected_parses",
                        selection.article_date_range,
                        selection.eligible_candidate_parse_ids,
                        selection.selected_candidate_parse_ids,
                        selection.candidate_evaluations,
                        None,
                        None,
                        None,
                        None,
                    )
                )
            except Exception as error:
                results.append(
                    MatchArticlesItem(
                        article_input.parse_id,
                        "failed",
                        None,
                        type(error).__name__,
                        "match_article_failed",
                        selection.article_date_range,
                        selection.eligible_candidate_parse_ids,
                        selection.selected_candidate_parse_ids,
                        selection.candidate_evaluations,
                        None,
                        None,
                        None,
                        None,
                    )
                )
            else:
                results.append(
                    MatchArticlesItem(
                        article_input.parse_id,
                        "run_available",
                        None,
                        None,
                        None,
                        selection.article_date_range,
                        selection.eligible_candidate_parse_ids,
                        selection.selected_candidate_parse_ids,
                        selection.candidate_evaluations,
                        run.id,
                        run.reused,
                        run.status,
                        run.summary,
                    )
                )
        return MatchArticlesReport(tuple(thread_parse_ids), tuple(results))

    def get_match(
        self,
        match_run_id: int,
        *,
        limit: int = 50,
        offset: int = 0,
        listed_post_id: int | None = None,
        mechanical_status: MechanicalStatus | None = None,
    ) -> MatchResult:
        self._validate_page(limit, offset)
        if listed_post_id is not None and listed_post_id < 1:
            raise InputValidationError("listed_post_id must be positive")
        if mechanical_status is not None and mechanical_status not in {
            "matched",
            "ambiguous",
            "conflict",
            "unmatched",
        }:
            raise InputValidationError(f"unsupported mechanical status: {mechanical_status}")
        run = self.repository.get_match(match_run_id)
        if run is None:
            raise InputValidationError(f"match run {match_run_id} was not found")
        candidates = self.repository.list_match_candidates(
            match_run_id,
            limit=limit,
            offset=offset,
            listed_post_id=listed_post_id,
            mechanical_status=mechanical_status,
        )
        return MatchResult(run, candidates)

    def decide_match(
        self,
        match_candidate_id: int,
        decision: Decision,
        *,
        actor: DecisionActor,
        reason: str,
    ) -> MatchDecision:
        if match_candidate_id < 1:
            raise InputValidationError("match_candidate_id must be positive")
        if decision not in {"adopt", "reject", "hold"}:
            raise InputValidationError(f"unsupported match decision: {decision}")
        if actor not in {"agent", "human"}:
            raise InputValidationError(f"unsupported decision actor: {actor}")
        cleaned_reason = reason.strip()
        if not cleaned_reason:
            raise InputValidationError("decision reason must not be empty")
        if len(cleaned_reason) > 2_000:
            raise InputValidationError("decision reason must not exceed 2000 characters")
        return self.repository.decide_match(
            match_candidate_id,
            decision=decision,
            actor=actor,
            reason=cleaned_reason,
        )

    def status(self) -> DiscoveryStatus:
        return self.repository.status()

    @staticmethod
    def _validate_page(limit: int, offset: int) -> None:
        if limit < 1 or limit > _MAX_PAGE_SIZE:
            raise InputValidationError(f"page limit must be between 1 and {_MAX_PAGE_SIZE}")
        if offset < 0:
            raise InputValidationError("page offset must not be negative")


_MAX_PAGE_SIZE = 200


def _match_input_fingerprint(
    article_parse_id: int,
    article_fingerprint: str,
    candidate_fingerprints: tuple[tuple[int, str], ...],
) -> str:
    payload = {
        "article_parse_id": article_parse_id,
        "article_fingerprint": article_fingerprint,
        "candidate_parses": candidate_fingerprints,
        "rules_revision": MATCH_RULES_REVISION,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _optional_filter(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None
