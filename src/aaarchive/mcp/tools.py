"""MCP tool definitions; all work is delegated to AAArchive services."""

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict
from typing import Any, Literal, cast

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

from aaarchive import __version__
from aaarchive.acquisition import AcquisitionService
from aaarchive.classification.models import (
    Acceptance,
    ActorStatus,
    ListingStatus,
    PostKind,
    WorkBelonging,
)
from aaarchive.classification.rules import RULES_VERSION
from aaarchive.classification.service import ClassificationService
from aaarchive.discovery.bulk_matching import (
    MAX_BULK_ARTICLE_PARSE_IDS,
    MAX_MATCH_CANDIDATE_PARSE_IDS,
    MAX_THREAD_PARSE_POOL_IDS,
)
from aaarchive.discovery.service import CandidateStatus, DiscoveryService, MechanicalStatus
from aaarchive.errors import InputValidationError
from aaarchive.http_acquisition import URLValidator
from aaarchive.mcp.auth import JWTAccessTokenVerifier, OAuthJWTConfig
from aaarchive.mcp.projects import ProjectRegistry
from aaarchive.mcp.security import PublicURLPolicy
from aaarchive.parsing.models import PageKind
from aaarchive.parsing.repository import ParseRepository
from aaarchive.parsing.service import ParseService
from aaarchive.workspace import Workspace

_MAX_RESPONSE_BYTES = 60 * 1024
_MAX_TOOL_PAGE = 50
_MAX_BODY_CHARS = 12_000
_MAX_BATCH_URLS = 2
_PAGE_KINDS: tuple[PageKind, ...] = (
    "board_index",
    "thread",
    "aggregator_index",
    "aggregator_article",
    "unknown",
)
_SOURCE_KINDS = ("aggregator_index", "aggregator_article", "board_index", "thread", "unknown")


class MCPToolset:
    def __init__(
        self,
        registry: ProjectRegistry,
        *,
        url_policy: PublicURLPolicy | None = None,
        acquisition_factory: Callable[[Workspace, URLValidator], AcquisitionService] | None = None,
        oauth: OAuthJWTConfig | None = None,
    ) -> None:
        self.registry = registry
        self.url_policy = url_policy or PublicURLPolicy()
        self.acquisition_factory = acquisition_factory
        self.oauth = oauth

    def build_server(self) -> MCPServer:
        server_options: dict[str, Any] = {}
        if self.oauth is not None:
            auth_settings = AuthSettings.model_validate(
                {
                    "issuer_url": self.oauth.issuer_url,
                    "resource_server_url": self.oauth.resource_server_url,
                    "required_scopes": list(self.oauth.required_scopes),
                    "validate_token_resource": False,
                }
            )
            server_options = {
                "token_verifier": JWTAccessTokenVerifier(self.oauth),
                "auth": auth_settings,
            }
        server = MCPServer(
            name="AAArchive",
            version=__version__,
            instructions=(
                "AAArchive searches saved board/thread observations, records candidate evidence, "
                "and compares listed posts with parsed thread observations. Use project IDs from "
                "project_list. Search results contain short body samples; request parsed_get with "
                "include_body=true and body_offset to read a body in bounded chunks. Machine "
                "matches are evidence only; record adoption decisions separately with a reason."
            ),
            **server_options,
        )
        tool_meta: dict[str, object] | None = None
        if self.oauth is not None:
            tool_meta = {
                "securitySchemes": [{"type": "oauth2", "scopes": list(self.oauth.required_scopes)}]
            }

        def register_tool(
            description: str,
        ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
            return server.tool(description=description, meta=tool_meta)

        @register_tool("Describe supported AAArchive operations and response limits.")
        def describe() -> str:
            return _render(
                {
                    "name": "AAArchive",
                    "version": __version__,
                    "schema_version": 4,
                    "tools": [
                        "project_list",
                        "project_create",
                        "project_status",
                        "source_add",
                        "source_list",
                        "acquire_parse",
                        "parsed_list",
                        "parsed_get",
                        "search_threads",
                        "search_posts",
                        "candidate_add",
                        "candidate_list",
                        "match_article",
                        "match_articles",
                        "match_get",
                        "match_decide",
                        "discovery_status",
                        "author_identity_create",
                        "author_identity_list",
                        "classification_create",
                        "classification_run_get",
                        "classification_run_list",
                        "classification_posts",
                        "classification_post_get",
                    ],
                    "max_response_bytes": _MAX_RESPONSE_BYTES,
                    "body_opt_in": True,
                    "body_chunk_max_chars": _MAX_BODY_CHARS,
                    "batch_url_max": _MAX_BATCH_URLS,
                    "match_articles_limits": {
                        "article_parse_ids_max": MAX_BULK_ARTICLE_PARSE_IDS,
                        "thread_parse_ids_max": MAX_THREAD_PARSE_POOL_IDS,
                        "selected_thread_parse_ids_max": MAX_MATCH_CANDIDATE_PARSE_IDS,
                        "date_format": "YYYY/MM/DD(weekday) HH:MM:SS",
                    },
                    "classification_limits": {
                        "rules_version": RULES_VERSION,
                        "trip_aliases_max": 20,
                        "thread_parse_ids_max": 50,
                        "article_parse_ids_max": 200,
                        "selected_match_run_ids_max": 200,
                        "page_max": 50,
                        "article_coverage_default": "unknown",
                        "article_coverage_values": ["complete", "partial", "unknown"],
                        "actor_status_values": ["target_author", "other_author", "unknown"],
                        "listing_status_values": ["listed", "not_listed", "unknown"],
                        "work_belonging_values": ["target", "other_work", "unrelated", "unknown"],
                        "post_kind_values": [
                            "main",
                            "title",
                            "bonus",
                            "correction",
                            "setting",
                            "notice",
                            "chat",
                            "reader",
                            "unknown",
                        ],
                        "acceptance_values": ["included", "excluded", "pending"],
                        "origin_values": ["deterministic", "model", "human", "default"],
                        "body_included": False,
                    },
                    "workspace_roots": self.registry.roots_for_tools(),
                }
            )

        @register_tool("List projects found within configured workspace roots.")
        def project_list(limit: int = 50, offset: int = 0) -> str:
            _validate_page(limit, offset)
            total, projects = self.registry.list_projects(limit=limit, offset=offset)
            return _render(
                {
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "next_offset": _next_offset(offset, limit, len(projects), total),
                    "projects": [
                        {
                            "root_id": item.root_id,
                            "project_id": item.project_id,
                            "name": item.name,
                        }
                        for item in projects
                    ],
                }
            )

        @register_tool("Create a project under a root_id returned by project_list.")
        def project_create(root_id: str, name: str) -> str:
            entry = self.registry.create(root_id, name)
            return _render(
                {
                    "status": "succeeded",
                    "root_id": entry.root_id,
                    "project_id": entry.project_id,
                    "name": entry.name,
                }
            )

        @register_tool("Return project, acquisition, parse, and discovery counts.")
        def project_status(project_id: str) -> str:
            workspace = self.registry.get(project_id).workspace
            return _render(
                {
                    "workspace": asdict(workspace.status()),
                    "discovery": asdict(DiscoveryService(workspace).status()),
                }
            )

        @register_tool("Register an HTTP(S) source URL for a project.")
        def source_add(project_id: str, url: str, kind: str = "unknown") -> str:
            if kind not in _SOURCE_KINDS:
                raise InputValidationError("unsupported source kind")
            seed = self.registry.get(project_id).workspace.add_source(url, kind)
            return _render(asdict(seed))

        @register_tool("List registered source URLs with pagination.")
        def source_list(project_id: str, limit: int = 50, offset: int = 0) -> str:
            _validate_page(limit, offset)
            workspace = self.registry.get(project_id).workspace
            total, sources = workspace.list_sources(limit=limit, offset=offset)
            return _render(
                {
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "next_offset": _next_offset(offset, limit, len(sources), total),
                    "sources": [asdict(item) for item in sources],
                }
            )

        @register_tool(
            "Acquire up to two explicit public URLs and optionally parse each saved fetch. "
            "Cached successful fetches are reused unless refresh=true."
        )
        def acquire_parse(
            project_id: str,
            urls: list[str],
            parse: bool = True,
            refresh: bool = False,
            page_kind: str | None = None,
        ) -> str:
            if not urls or len(urls) > _MAX_BATCH_URLS:
                raise InputValidationError("acquire_parse accepts one or two URLs")
            selected_kind = _optional_page_kind(page_kind)
            workspace = self.registry.get(project_id).workspace
            acquisitions: list[dict[str, object]] = []
            service = self._acquisition_service(workspace)
            with service:
                for url in urls:
                    acquired = service.acquire_url(url, refresh=refresh)
                    result: dict[str, object] = {"acquisition": asdict(acquired)}
                    if acquired.status != "succeeded" or acquired.fetch_id is None:
                        result["status"] = "failed"
                        DiscoveryService(workspace).repository.update_candidate_status(
                            acquired.requested_url or url, "acquire_failed"
                        )
                        acquisitions.append(result)
                        continue
                    if not parse:
                        result["status"] = "acquired"
                        DiscoveryService(workspace).repository.update_candidate_status(
                            acquired.requested_url or url, "acquired"
                        )
                        acquisitions.append(result)
                        continue
                    parsed = ParseService(workspace).parse_fetch(
                        acquired.fetch_id, page_kind=selected_kind
                    )
                    result["parse"] = asdict(parsed.record)
                    result["parse_reused"] = parsed.reused
                    result["diagnostics"] = [
                        asdict(diagnostic)
                        for diagnostic in ParseRepository(workspace).get_diagnostics(
                            parsed.record.id
                        )[:10]
                    ]
                    is_parsed = parsed.record.status in {"succeeded", "partial"}
                    result["status"] = parsed.record.status
                    DiscoveryService(workspace).repository.update_candidate_status(
                        acquired.requested_url or url,
                        "parsed" if is_parsed else "acquired",
                    )
                    acquisitions.append(result)
            statuses = [str(item["status"]) for item in acquisitions]
            success_statuses = {"succeeded", "partial", "acquired"}
            has_success = any(status in success_statuses for status in statuses)
            if not has_success:
                overall = "failed"
            elif any(status == "partial" for status in statuses) or not all(
                status in success_statuses for status in statuses
            ):
                overall = "partial"
            else:
                overall = "succeeded"
            return _render({"status": overall, "results": acquisitions})

        @register_tool("List parse records saved for a project or fetch.")
        def parsed_list(
            project_id: str,
            fetch_id: int | None = None,
            limit: int = 25,
            offset: int = 0,
        ) -> str:
            _validate_page(limit, offset, maximum=50)
            repository = ParseRepository(self.registry.get(project_id).workspace)
            total = repository.count_parses(fetch_id=fetch_id)
            records = repository.list_parses(fetch_id=fetch_id, limit=limit, offset=offset)
            return _render(
                {
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "next_offset": _next_offset(offset, limit, len(records), total),
                    "parses": [asdict(item) for item in records],
                }
            )

        @register_tool(
            "Read one parsed item page. Bodies are omitted by default; when requested, "
            "use body_offset to retrieve further chunks of the selected post."
        )
        def parsed_get(
            project_id: str,
            parse_id: int,
            limit: int = 20,
            offset: int = 0,
            include_body: bool = False,
            body_offset: int = 0,
            body_chars: int = 4_000,
            diagnostic_offset: int = 0,
        ) -> str:
            if include_body and limit != 1:
                raise InputValidationError("include_body=true requires limit=1")
            if body_offset < 0 or body_chars < 1 or body_chars > _MAX_BODY_CHARS:
                raise InputValidationError(
                    "body_offset must be non-negative and body_chars 1-12000"
                )
            if diagnostic_offset < 0:
                raise InputValidationError("diagnostic_offset must not be negative")
            _validate_page(limit, offset, maximum=50)
            workspace = self.registry.get(project_id).workspace
            repository = ParseRepository(workspace)
            record = repository.get_parse(parse_id)
            if record is None:
                raise InputValidationError(f"parse {parse_id} was not found")
            page = repository.get_page(
                parse_id,
                limit=limit,
                offset=offset,
                include_body=include_body,
            )
            if page is None:
                raise InputValidationError(f"parse {parse_id} was not found")
            page_data: dict[str, Any] = asdict(page)
            body: str | None = None
            body_post: dict[str, Any] | None = None
            if include_body and page_data["posts"]:
                body_post = page_data["posts"][0]
                body = body_post.pop("body") or ""
            else:
                for post in page_data["posts"]:
                    post.pop("body", None)
            diagnostics = repository.get_diagnostics(parse_id)
            diagnostic_page = diagnostics[diagnostic_offset : diagnostic_offset + 20]
            result: dict[str, object] = {
                "parse": asdict(record),
                "page": page_data,
                "page_metadata": {
                    "limit": limit,
                    "offset": offset,
                    "total": record.record_count,
                    "next_offset": _next_offset(
                        offset, limit, len(_page_items(page_data)), record.record_count
                    ),
                },
                "diagnostics": [asdict(item) for item in diagnostic_page],
                "diagnostics_total": len(diagnostics),
                "diagnostics_next_offset": (
                    diagnostic_offset + len(diagnostic_page)
                    if diagnostic_offset + len(diagnostic_page) < len(diagnostics)
                    else None
                ),
            }
            if body is not None and body_post is not None:
                start, end = _bounded_body_window(
                    body,
                    body_offset,
                    body_chars,
                    result,
                    body_post,
                )
                body_post["body"] = body[start:end]
                body_chunk = {
                    "offset": start,
                    "next_offset": end if end < len(body) else None,
                    "total_chars": len(body),
                    "truncated": end < len(body),
                }
                result["body_chunk"] = body_chunk
            return _render(result)

        @register_tool("Search saved board and thread observations by title and keys.")
        def search_threads(
            project_id: str,
            title_contains: str | None = None,
            board_key_contains: str | None = None,
            thread_key_contains: str | None = None,
            limit: int = 50,
            offset: int = 0,
        ) -> str:
            _validate_page(limit, offset, maximum=_MAX_TOOL_PAGE)
            page = DiscoveryService(self.registry.get(project_id).workspace).search_threads(
                title_contains=title_contains,
                board_key_contains=board_key_contains,
                thread_key_contains=thread_key_contains,
                limit=limit,
                offset=offset,
            )
            return _render(_page_payload(page.total, page.limit, page.offset, page.items))

        @register_tool(
            "Search original and listed post observations. Filters are literal substrings; "
            "returned bodies are short samples only."
        )
        def search_posts(
            project_id: str,
            scope: Literal["all", "original", "listed"] = "all",
            parse_id: int | None = None,
            number: int | None = None,
            trip_contains: str | None = None,
            uid_contains: str | None = None,
            datetime_contains: str | None = None,
            body_contains: str | None = None,
            title_contains: str | None = None,
            board_key_contains: str | None = None,
            thread_key_contains: str | None = None,
            limit: int = 30,
            offset: int = 0,
        ) -> str:
            _validate_page(limit, offset, maximum=_MAX_TOOL_PAGE)
            page = DiscoveryService(self.registry.get(project_id).workspace).search_posts(
                scope=scope,
                parse_id=parse_id,
                number=number,
                trip_contains=trip_contains,
                uid_contains=uid_contains,
                datetime_contains=datetime_contains,
                body_contains=body_contains,
                title_contains=title_contains,
                board_key_contains=board_key_contains,
                thread_key_contains=thread_key_contains,
                limit=limit,
                offset=offset,
                sample_chars=120,
            )
            return _render(_page_payload(page.total, page.limit, page.offset, page.items))

        @register_tool("Add or append evidence for an original-thread candidate URL.")
        def candidate_add(
            project_id: str,
            url: str,
            reason: str,
            source_parse_id: int | None = None,
            listed_post_id: int | None = None,
            post_observation_id: int | None = None,
            reference_url: str | None = None,
            created_by: Literal["agent", "human", "system"] = "agent",
        ) -> str:
            candidate = DiscoveryService(self.registry.get(project_id).workspace).add_candidate(
                url,
                reason,
                source_parse_id=source_parse_id,
                listed_post_id=listed_post_id,
                post_observation_id=post_observation_id,
                reference_url=reference_url,
                created_by=created_by,
            )
            return _render(_candidate_payload(candidate))

        @register_tool("List saved original-thread candidates and their latest evidence.")
        def candidate_list(
            project_id: str,
            status: str | None = None,
            limit: int = 10,
            offset: int = 0,
        ) -> str:
            _validate_page(limit, offset, maximum=10)
            page = DiscoveryService(self.registry.get(project_id).workspace).list_candidates(
                status=None if status is None else _candidate_status(status),
                limit=limit,
                offset=offset,
            )
            return _render(
                {
                    "total": page.total,
                    "limit": page.limit,
                    "offset": page.offset,
                    "next_offset": _next_offset(
                        page.offset, page.limit, len(page.items), page.total
                    ),
                    "items": [_candidate_payload(item) for item in page.items],
                }
            )

        @register_tool("Match one article parse against up to twenty saved thread parses.")
        def match_article(
            project_id: str,
            article_parse_id: int,
            candidate_parse_ids: list[int],
        ) -> str:
            if len(candidate_parse_ids) > 20:
                raise InputValidationError("at most 20 candidate thread parses can be matched")
            run = DiscoveryService(self.registry.get(project_id).workspace).match_article(
                article_parse_id, candidate_parse_ids
            )
            return _render(asdict(run))

        @register_tool(
            "Select dated thread parses from an explicit pool and match up to ten article parses."
        )
        def match_articles(
            project_id: str,
            article_parse_ids: list[int],
            thread_parse_ids: list[int],
        ) -> str:
            report = DiscoveryService(self.registry.get(project_id).workspace).match_articles(
                article_parse_ids, thread_parse_ids
            )
            return _render(asdict(report))

        @register_tool("Read a match run and one paginated page of its evidence.")
        def match_get(
            project_id: str,
            match_run_id: int,
            limit: int = 20,
            offset: int = 0,
            listed_post_id: int | None = None,
            mechanical_status: MechanicalStatus | None = None,
        ) -> str:
            _validate_page(limit, offset, maximum=20)
            result = DiscoveryService(self.registry.get(project_id).workspace).get_match(
                match_run_id,
                limit=limit,
                offset=offset,
                listed_post_id=listed_post_id,
                mechanical_status=mechanical_status,
            )
            return _render(
                {
                    "run": asdict(result.run),
                    "candidates": _page_payload(
                        result.candidates.total,
                        result.candidates.limit,
                        result.candidates.offset,
                        result.candidates.items,
                    ),
                }
            )

        @register_tool("Record a reasoned agent or human adoption, rejection, or hold.")
        def match_decide(
            project_id: str,
            match_candidate_id: int,
            decision: Literal["adopt", "reject", "hold"],
            reason: str,
            actor: Literal["agent", "human"] = "agent",
        ) -> str:
            service = DiscoveryService(self.registry.get(project_id).workspace)
            return _render(
                asdict(
                    service.decide_match(match_candidate_id, decision, actor=actor, reason=reason)
                )
            )

        @register_tool("Summarize project source, parsed-item, candidate, and match state.")
        def discovery_status(project_id: str) -> str:
            status = DiscoveryService(self.registry.get(project_id).workspace).status()
            return _render(asdict(status))

        @register_tool(
            "Create or reuse an explicit author identity from exact trip aliases and provenance."
        )
        def author_identity_create(
            project_id: str,
            label: str,
            trip_aliases: list[str],
            evidence: str,
            configured_by: Literal["user", "agent"] = "user",
        ) -> str:
            identity = ClassificationService(
                self.registry.get(project_id).workspace
            ).create_author_identity(
                label=label,
                trip_aliases=tuple(trip_aliases),
                configured_by=configured_by,
                evidence=evidence,
            )
            return _render(asdict(identity))

        @register_tool("List configured author identities for a project.")
        def author_identity_list(project_id: str, limit: int = 20, offset: int = 0) -> str:
            _validate_page(limit, offset, maximum=50)
            page = ClassificationService(
                self.registry.get(project_id).workspace
            ).list_author_identities(limit=limit, offset=offset)
            return _render(_page_payload(page.total, page.limit, page.offset, page.items))

        @register_tool(
            "Create or reuse a deterministic author-classification snapshot "
            "from explicit parses and match runs."
        )
        def classification_create(
            project_id: str,
            author_identity_id: int,
            thread_parse_ids: list[int],
            article_parse_ids: list[int],
            selected_match_run_ids: list[int],
            article_coverage: Literal["complete", "partial", "unknown"] = "unknown",
        ) -> str:
            result = ClassificationService(self.registry.get(project_id).workspace).create_run(
                author_identity_id=author_identity_id,
                thread_parse_ids=tuple(thread_parse_ids),
                article_parse_ids=tuple(article_parse_ids),
                selected_match_run_ids=tuple(selected_match_run_ids),
                article_coverage=article_coverage,
            )
            return _render(asdict(result))

        @register_tool("Read one immutable author-classification run summary.")
        def classification_run_get(project_id: str, classification_run_id: int) -> str:
            result = ClassificationService(self.registry.get(project_id).workspace).get_run(
                classification_run_id
            )
            return _render(asdict(result))

        @register_tool("List immutable author-classification run summaries.")
        def classification_run_list(project_id: str, limit: int = 20, offset: int = 0) -> str:
            _validate_page(limit, offset, maximum=50)
            page = ClassificationService(self.registry.get(project_id).workspace).list_runs(
                limit=limit, offset=offset
            )
            return _render(_page_payload(page.total, page.limit, page.offset, page.items))

        @register_tool(
            "List classified original posts with independent author, listing, work, "
            "kind, and acceptance filters."
        )
        def classification_posts(
            project_id: str,
            classification_run_id: int,
            limit: int = 50,
            offset: int = 0,
            actor_status: ActorStatus | None = None,
            listing_status: ListingStatus | None = None,
            work_belonging: WorkBelonging | None = None,
            post_kind: PostKind | None = None,
            acceptance: Acceptance | None = None,
        ) -> str:
            _validate_page(limit, offset, maximum=50)
            page = ClassificationService(self.registry.get(project_id).workspace).list_posts(
                classification_run_id,
                limit=limit,
                offset=offset,
                actor_status=actor_status,
                listing_status=listing_status,
                work_belonging=work_belonging,
                post_kind=post_kind,
                acceptance=acceptance,
            )
            return _render(_page_payload(page.total, page.limit, page.offset, page.items))

        @register_tool(
            "Read one classified post with paged observation and article-match "
            "references; bodies are omitted."
        )
        def classification_post_get(
            project_id: str,
            classification_run_id: int,
            classification_post_id: int,
            listing_limit: int = 20,
            listing_offset: int = 0,
            observation_limit: int = 20,
            observation_offset: int = 0,
        ) -> str:
            _validate_page(listing_limit, listing_offset, maximum=50)
            _validate_page(observation_limit, observation_offset, maximum=50)
            result = ClassificationService(self.registry.get(project_id).workspace).get_post(
                classification_run_id,
                classification_post_id,
                listing_limit=listing_limit,
                listing_offset=listing_offset,
                observation_limit=observation_limit,
                observation_offset=observation_offset,
            )
            return _render(asdict(result))

        return server

    def _acquisition_service(self, workspace: Workspace) -> AcquisitionService:
        if self.acquisition_factory is not None:
            return self.acquisition_factory(workspace, self.url_policy.validate)
        return AcquisitionService(workspace, url_validator=self.url_policy.validate)


def _render(value: object) -> str:
    serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) <= _MAX_RESPONSE_BYTES:
        return serialized
    return json.dumps(
        {
            "status": "response_limited",
            "max_response_bytes": _MAX_RESPONSE_BYTES,
            "message": "Reduce the page limit or request one body chunk at a time.",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _page_payload(total: int, limit: int, offset: int, items: Iterable[Any]) -> dict[str, object]:
    materialized = list(items)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "next_offset": _next_offset(offset, limit, len(materialized), total),
        "items": [asdict(item) for item in materialized],
    }


def _next_offset(offset: int, limit: int, returned: int, total: int) -> int | None:
    next_offset = offset + returned
    return next_offset if returned == limit and next_offset < total else None


def _candidate_payload(candidate: Any) -> dict[str, Any]:
    payload = asdict(candidate)
    evidence: list[dict[str, Any]] = payload["recent_evidence"][-2:]
    for item in evidence:
        reason = item["reason"]
        if len(reason) > 500:
            item["reason"] = reason[:500]
            item["reason_truncated"] = True
            item["reason_total_chars"] = len(reason)
    payload["recent_evidence"] = evidence
    return payload


def _validate_page(limit: int, offset: int, *, maximum: int = 200) -> None:
    if limit < 1 or limit > maximum or offset < 0:
        raise InputValidationError(f"page limit must be 1-{maximum} and offset non-negative")


def _optional_page_kind(value: str | None) -> PageKind | None:
    if value is None:
        return None
    if value not in _PAGE_KINDS:
        raise InputValidationError("unsupported parse page kind")
    return value


def _candidate_status(value: str) -> CandidateStatus:
    allowed = {
        "candidate",
        "acquired",
        "parsed",
        "adopted",
        "rejected",
        "hold",
        "acquire_failed",
    }
    if value not in allowed:
        raise InputValidationError("unsupported candidate status")
    return cast(CandidateStatus, value)


def _page_items(page: dict[str, Any]) -> list[Any]:
    for key in ("posts", "board_entries", "index_entries"):
        value = page[key]
        if isinstance(value, list) and value:
            return value
    return []


def _bounded_body_window(
    body: str,
    offset: int,
    requested_chars: int,
    base: dict[str, Any],
    post: dict[str, Any],
) -> tuple[int, int]:
    start = min(offset, len(body))
    low, high = 0, min(requested_chars, len(body) - start)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = dict(base)
        candidate_page = dict(candidate["page"])
        candidate_posts = list(candidate_page["posts"])
        candidate_post = dict(post)
        candidate_post["body"] = body[start : start + middle]
        candidate_posts[0] = candidate_post
        candidate_page["posts"] = candidate_posts
        candidate["page"] = candidate_page
        encoded_length = len(
            json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        if encoded_length <= _MAX_RESPONSE_BYTES - 2_048:
            low = middle
        else:
            high = middle - 1
    return start, start + low
