"""MCP curation and novel-export tools, kept separate from general archive tools."""

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aaarchive.classification.models import (
    ActorStatus,
    ListingStatus,
    PostKind,
    WorkBelonging,
)
from aaarchive.curation.novel_export import (
    MAX_NOVEL_RESPONSE_BYTES,
    NovelExportService,
)
from aaarchive.curation.service import MAX_ARTICLE_ORDER, CurationService
from aaarchive.curation.service import MAX_PAGE_SIZE as MAX_CURATION_PAGE
from aaarchive.errors import InputValidationError
from aaarchive.mcp.projects import ProjectRegistry

_MAX_RESPONSE_BYTES = 60 * 1024
_MAX_BODY_CHARS = 12_000


def register_curation_tools(
    server: MCPServer,
    registry: ProjectRegistry,
    *,
    tool_meta: dict[str, object] | None,
) -> None:
    def register_tool(
        description: str,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return server.tool(description=description, meta=tool_meta)

    @register_tool("Create or reuse a v7 episode curation snapshot from explicit I4-A/B inputs.")
    def curation_create(
        project_id: str,
        classification_run_id: int,
        semantic_result_ids: list[int],
        article_order: Annotated[
            list[dict[str, object]], Field(min_length=1, max_length=MAX_ARTICLE_ORDER)
        ],
        actor_label: str = "external-agent",
    ) -> str:
        result = CurationService(registry.get(project_id).workspace).create(
            classification_run_id=classification_run_id,
            semantic_result_ids=tuple(semantic_result_ids),
            article_order=article_order,
            actor_label=actor_label,
        )
        return _render(asdict(result))

    @register_tool("List curation snapshots for a project.")
    def curation_list(project_id: str, limit: int = 50, offset: int = 0) -> str:
        _validate_page(limit, offset)
        page = CurationService(registry.get(project_id).workspace).list(limit=limit, offset=offset)
        return _render_bounded_page(page.total, page.limit, page.offset, page.items)

    @register_tool("Read one curation snapshot and its revision/coverage summary.")
    def curation_get(project_id: str, curation_run_id: int) -> str:
        result = CurationService(registry.get(project_id).workspace).get(curation_run_id)
        return _render(asdict(result))

    @register_tool("List active episodes in explicit curation order.")
    def episode_list(
        project_id: str, curation_run_id: int, limit: int = 50, offset: int = 0
    ) -> str:
        _validate_page(limit, offset)
        page = CurationService(registry.get(project_id).workspace).episodes(
            curation_run_id, limit=limit, offset=offset
        )
        return _render_bounded_page(page.total, page.limit, page.offset, page.items)

    @register_tool("Read one episode and one page of source occurrences without body text.")
    def episode_get(
        project_id: str,
        curation_run_id: int,
        episode_id: int,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        _validate_page(limit, offset)
        result = CurationService(registry.get(project_id).workspace).episode(
            curation_run_id, episode_id, limit=limit, offset=offset
        )
        return _render_episode_page(result)

    @register_tool("List unassigned, held, or pending curation candidates with evidence filters.")
    def curation_candidates(
        project_id: str,
        curation_run_id: int,
        limit: int = 100,
        offset: int = 0,
        acceptance: Literal["included", "excluded", "pending"] | None = None,
        eligibility: Literal["candidate", "held", "unknown"] | None = None,
        actor_status: ActorStatus | None = None,
        listing_status: ListingStatus | None = None,
        work_belonging: WorkBelonging | None = None,
        post_kind: PostKind | None = None,
    ) -> str:
        _validate_page(limit, offset)
        page = CurationService(registry.get(project_id).workspace).candidates(
            curation_run_id,
            limit=limit,
            offset=offset,
            acceptance=acceptance,
            eligibility=eligibility,
            actor_status=actor_status,
            listing_status=listing_status,
            work_belonging=work_belonging,
            post_kind=post_kind,
        )
        return _render_bounded_page(page.total, page.limit, page.offset, page.items)

    @register_tool("List correction, supplement, duplicate, and scoped author override reviews.")
    def curation_reviews(
        project_id: str,
        curation_run_id: int,
        limit: int = 100,
        offset: int = 0,
        review_kind: Literal["relation", "author_override"] | None = None,
        status: Literal["pending", "applied", "rejected", "active", "superseded", "stale"]
        | None = None,
        relation_type: Literal["correction", "supplement", "duplicate", "intro_reference"]
        | None = None,
        classification_post_id: int | None = None,
    ) -> str:
        _validate_page(limit, offset)
        page = CurationService(registry.get(project_id).workspace).reviews(
            curation_run_id,
            limit=limit,
            offset=offset,
            review_kind=review_kind,
            status=status,
            relation_type=relation_type,
            classification_post_id=classification_post_id,
        )
        return _render_bounded_page(page.total, page.limit, page.offset, page.items)

    @register_tool("Apply one atomic, revision-checked batch of episode and item edits.")
    def curation_apply(
        project_id: str,
        curation_run_id: int,
        expected_revision: int,
        actor_label: str,
        operations: list[dict[str, object]],
    ) -> str:
        try:
            result = CurationService(registry.get(project_id).workspace).apply(
                curation_run_id=curation_run_id,
                expected_revision=expected_revision,
                actor_label=actor_label,
                operations=operations,
            )
        except InputValidationError as error:
            raise ToolError(str(error)) from None
        return _render(asdict(result))

    @register_tool(
        "Read the current curation projection and optionally one bounded effective-text chunk."
    )
    def curation_projection(
        project_id: str,
        curation_run_id: int,
        episode_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
        body_item_id: int | None = None,
        body_offset: int = 0,
        body_chars: int = 0,
    ) -> str:
        _validate_page(limit, offset)
        if body_chars > _MAX_BODY_CHARS:
            raise InputValidationError(f"body_chars must not exceed {_MAX_BODY_CHARS}")
        service = CurationService(registry.get(project_id).workspace)
        current_limit = limit
        while current_limit >= 1:
            result = service.projection(
                curation_run_id,
                episode_id=episode_id,
                limit=current_limit,
                offset=offset,
                body_item_id=body_item_id,
                body_offset=body_offset,
                body_chars=body_chars,
            )
            rendered = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            if len(rendered.encode("utf-8")) <= _MAX_RESPONSE_BYTES:
                return rendered
            current_limit -= 1
        raise InputValidationError("one curation projection item exceeds the response limit")

    @register_tool(
        "Summarize curation progress, held/unknown decisions, order, and stale references."
    )
    def curation_progress(project_id: str, curation_run_id: int) -> str:
        result = CurationService(registry.get(project_id).workspace).progress(curation_run_id)
        return _render(result)

    @register_tool(
        "Read included content for one episode at a pinned revision using byte-bounded pages. "
        "Pass the returned next_cursor item_offset and body_offset to continue."
    )
    def novel_episode_page(
        project_id: str,
        curation_run_id: int,
        episode_id: int,
        expected_revision: int,
        item_offset: int = 0,
        body_offset: int = 0,
        item_limit: int = 50,
        byte_budget: int = 48_000,
    ) -> str:
        try:
            result = NovelExportService(registry.get(project_id).workspace).episode_page(
                curation_run_id,
                episode_id,
                expected_revision=expected_revision,
                item_offset=item_offset,
                body_offset=body_offset,
                item_limit=item_limit,
                byte_budget=byte_budget,
            )
        except InputValidationError as error:
            raise ToolError(str(error)) from None
        rendered = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        if len(rendered.encode("utf-8")) > MAX_NOVEL_RESPONSE_BYTES:
            raise ToolError("episode page exceeds the response byte limit")
        return rendered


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


def _render_episode_page(result: dict[str, object]) -> str:
    episode = result["episode"]
    page = result["items"]
    if not isinstance(episode, dict) or not isinstance(page, dict):
        raise InputValidationError("episode response is invalid")
    items = page.get("items")
    if not isinstance(items, (list, tuple)):
        raise InputValidationError("episode item response is invalid")
    items = cast(Sequence[object], items)
    offset = int(page["offset"])
    total = int(page["total"])
    for count in range(len(items), 0, -1):
        payload = {
            "episode": episode,
            "items": {
                "total": total,
                "limit": int(page["limit"]),
                "offset": offset,
                "returned": count,
                "next_offset": offset + count if offset + count < total else None,
                "items": items[:count],
            },
        }
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(serialized.encode("utf-8")) <= _MAX_RESPONSE_BYTES:
            return serialized
    return _render({"status": "response_limited", "next_offset": offset})


def _render_bounded_page(total: int, limit: int, offset: int, items: Iterable[Any]) -> str:
    materialized = list(items)
    if not materialized:
        return _render(
            {
                "total": total,
                "limit": limit,
                "offset": offset,
                "next_offset": None,
                "items": [],
            }
        )
    for count in range(len(materialized), 0, -1):
        payload = {
            "total": total,
            "limit": limit,
            "offset": offset,
            "returned": count,
            "next_offset": offset + count if offset + count < total else None,
            "items": [asdict(item) for item in materialized[:count]],
        }
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(serialized.encode("utf-8")) <= _MAX_RESPONSE_BYTES:
            return serialized
    return _render({"status": "response_limited", "next_offset": offset})


def _validate_page(limit: int, offset: int) -> None:
    if limit < 1 or limit > MAX_CURATION_PAGE or offset < 0:
        raise InputValidationError(
            f"page limit must be 1-{MAX_CURATION_PAGE} and offset non-negative"
        )
