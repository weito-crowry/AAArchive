import asyncio
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette

from aaarchive.acquisition import AcquisitionService
from aaarchive.errors import InputValidationError
from aaarchive.mcp.auth import OAuthJWTConfig
from aaarchive.mcp.projects import ProjectRegistry
from aaarchive.mcp.security import PublicURLPolicy
from aaarchive.mcp.server import MCPSettings, build_http_app
from aaarchive.mcp.tools import MCPToolset
from aaarchive.workspace import Workspace

_ARTICLE_URL = "https://yarucha.blog.fc2.com/blog-entry-456.html"
_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000001/"
_THREAD_CANONICAL_URL = "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1700000001/"
_PARTIAL_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000002/"
_UNKNOWN_URL = "https://example.com/unknown"
_FAILED_URL = "https://example.com/not-found"
_TOKEN = "test-token-with-enough-randomness"
_BODY = "あ" * 18_000 + " distinct fictional AA source passage."


def test_mcp_client_acquires_parses_searches_matches_and_records_decision(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_mcp(tmp_path))


async def _exercise_mcp(tmp_path: Path) -> None:
    allowed_root = tmp_path / "allowed"
    workspace = Workspace.init(allowed_root / "fiction", "架空の作品")
    outside_workspace = Workspace.init(tmp_path / "outside", "範囲外の作品")
    registry = ProjectRegistry((allowed_root,))
    calls: list[str] = []
    article_html = (
        '<html><title>Fixture</title><div class="aa">'
        "<dt>7 名前: Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>"
        f"<dd>{_BODY}</dd>"
        "<dt>8 名前: OtherWriter ◆TripB 2024/01/03(水) 13:00:00 ID:UID8</dt>"
        "<dd>This listed post has no matching original thread observation.</dd></div></html>"
    )
    thread_html = (
        "<html><title>Fixture thread</title>"
        "<dt>7 名前: Writer ◆TripA 2024/01/02(火) 12:00:00 ID:UID7</dt>"
        f"<dd>{_BODY}</dd></html>"
    )

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url == httpx.URL(_ARTICLE_URL):
            content = article_html
        elif request.url == httpx.URL(_THREAD_URL):
            content = thread_html
        elif request.url == httpx.URL(_PARTIAL_THREAD_URL):
            content = (
                "<html><title>Partial fixture</title>"
                "<dt>20 名前: Writer ◆TripB 2024/01/03 12:00:00 ID:UID20</dt></html>"
            )
        elif request.url == httpx.URL(_FAILED_URL):
            return httpx.Response(404, request=request)
        else:
            content = "<html><title>Unknown fixture</title><p>unsupported parser</p></html>"
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=content.encode("utf-8"),
            request=request,
        )

    policy = PublicURLPolicy(resolver=lambda _host, _port: ("93.184.216.34",))

    def acquisition_factory(selected_workspace: Workspace, validator: Any) -> AcquisitionService:
        return AcquisitionService(
            selected_workspace,
            transport=httpx.MockTransport(handle),
            request_interval_seconds=0,
            sleep=lambda _seconds: None,
            url_validator=validator,
        )

    server = MCPToolset(
        registry,
        url_policy=policy,
        acquisition_factory=acquisition_factory,
    ).build_server()
    app = build_http_app(server, token=_TOKEN)
    mcp_app = cast(Starlette, app.inner)
    transport = httpx2.ASGITransport(app=app)

    async with httpx2.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1",
        timeout=30,
        trust_env=False,
    ) as unauthenticated:
        health = await unauthenticated.get("/health")
        denied = await unauthenticated.get("/mcp")
        invalid_token = await unauthenticated.get(
            "/mcp", headers={"Authorization": "Bearer invalid-token"}
        )
    assert health.status_code == 200
    assert denied.status_code == 401
    assert invalid_token.status_code == 401
    mcp_lifespan = mcp_app.router.lifespan_context(mcp_app)
    await mcp_lifespan.__aenter__()

    async with httpx2.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {_TOKEN}"},
        timeout=30,
        trust_env=False,
    ) as http_client:
        async with Client(
            streamable_http_client("http://127.0.0.1/mcp", http_client=http_client)
        ) as client:
            listed_tools = (await client.list_tools()).tools
            tool_names = {tool.name for tool in listed_tools}
            tools_by_name = {tool.name: tool.input_schema for tool in listed_tools}
            assert {
                "describe",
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
                "semantic_task_create",
                "semantic_tasks",
                "semantic_task_get",
                "semantic_results_submit",
                "semantic_results",
                "curation_create",
                "curation_list",
                "curation_get",
                "episode_list",
                "episode_get",
                "curation_candidates",
                "curation_reviews",
                "curation_apply",
                "curation_projection",
                "curation_progress",
            } <= tool_names
            assert len(tool_names) == 41
            classification_schema = tools_by_name["classification_create"]["properties"]
            assert classification_schema["thread_parse_ids"]["maxItems"] == 50
            assert classification_schema["article_parse_ids"]["maxItems"] == 1000
            assert classification_schema["selected_match_run_ids"]["maxItems"] == 1000
            curation_schema = tools_by_name["curation_create"]["properties"]
            assert curation_schema["article_order"]["maxItems"] == 1000
            identity_schema = tools_by_name["author_identity_create"]["properties"]
            cap_alias_array_schema = identity_schema["cap_aliases"]["anyOf"][0]
            assert cap_alias_array_schema["maxItems"] == 20
            described = _decode(await client.call_tool("describe", {}))
            assert described["schema_version"] == 7
            assert described["classification_limits"]["article_parse_ids_max"] == 1000
            assert described["classification_limits"]["selected_match_run_ids_max"] == 1000
            assert described["classification_limits"]["cap_aliases_max"] == 20
            assert described["classification_limits"]["identity_aliases_total_max"] == 20
            assert described["classification_limits"]["cap_alias_match_rule"] == (
                "exact name + provider=shitaraba + exact board key; only when trip is absent"
            )
            assert described["i5_curation"]["article_order_max"] == 1000
            assert described["max_response_bytes"] == 60 * 1024
            assert described["i5_curation"]["rules_version"] == "i5a-curation-1"
            assert described["i5_curation"]["edit_operations_max"] == 200
            assert "relation_update" in described["i5_curation"]["operations"]
            assert described["i5_curation"]["review_kinds"] == [
                "relation",
                "author_override",
            ]
            assert described["semantic_classification"]["rubric_version"] == (
                "i4b-semantic-classification-1"
            )
            assert described["semantic_classification"]["task_get_ids_max"] == 10
            assert described["semantic_classification"]["task_filter_scope"]["actor_status"] == (
                "I4-A snapshot"
            )
            assert described["match_articles_limits"] == {
                "article_parse_ids_max": 10,
                "thread_parse_ids_max": 50,
                "selected_thread_parse_ids_max": 20,
                "date_format": "YYYY/MM/DD(weekday) HH:MM:SS",
            }
            assert described["classification_limits"] == {
                "trip_aliases_max": 20,
                "cap_aliases_max": 20,
                "identity_aliases_total_max": 20,
                "cap_alias_match_rule": (
                    "exact name + provider=shitaraba + exact board key; only when trip is absent"
                ),
                "thread_parse_ids_max": 50,
                "article_parse_ids_max": 1000,
                "selected_match_run_ids_max": 1000,
                "page_max": 50,
                "article_coverage_default": "unknown",
                "rules_version": "i4a-author-classification-3",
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
            }

            listed = _decode(await client.call_tool("project_list", {"limit": 20}))
            assert listed["total"] == 1
            project_id = listed["projects"][0]["project_id"]
            assert project_id == workspace.project.id
            status = _decode(await client.call_tool("project_status", {"project_id": project_id}))
            assert status["workspace"]["project"]["id"] == project_id
            assert status["discovery"]["parsed_thread_count"] == 0

            created = _decode(
                await client.call_tool(
                    "project_create", {"root_id": "root-1", "name": "Another fixture"}
                )
            )
            assert created["status"] == "succeeded"
            projects_after_create = _decode(await client.call_tool("project_list", {"limit": 20}))
            assert projects_after_create["total"] == 2
            created_status = _decode(
                await client.call_tool("project_status", {"project_id": created["project_id"]})
            )
            assert created_status["workspace"]["project"]["id"] == created["project_id"]
            assert (
                await client.call_tool(
                    "project_status", {"project_id": outside_workspace.project.id}
                )
            ).is_error
            assert (
                await client.call_tool(
                    "acquire_parse",
                    {"project_id": project_id, "urls": ["http://127.0.0.1:8000/private"]},
                )
            ).is_error

            source = _decode(
                await client.call_tool(
                    "source_add",
                    {"project_id": project_id, "url": _ARTICLE_URL, "kind": "aggregator_article"},
                )
            )
            assert source["url"] == _ARTICLE_URL
            sources = _decode(await client.call_tool("source_list", {"project_id": project_id}))
            assert sources["total"] == 1
            initial_candidate = _decode(
                await client.call_tool(
                    "candidate_add",
                    {
                        "project_id": project_id,
                        "url": _THREAD_CANONICAL_URL,
                        "reason": "Canonical URL identity regression fixture",
                    },
                )
            )

            acquisition = _decode(
                await client.call_tool(
                    "acquire_parse",
                    {"project_id": project_id, "urls": [_ARTICLE_URL, _THREAD_URL]},
                )
            )
            assert acquisition["status"] == "succeeded"
            acquired_candidate = _decode(
                await client.call_tool("candidate_list", {"project_id": project_id})
            )
            assert acquired_candidate["items"][0]["id"] == initial_candidate["id"]
            assert acquired_candidate["items"][0]["status"] == "parsed"
            article_parse_id = acquisition["results"][0]["parse"]["id"]
            thread_parse_id = acquisition["results"][1]["parse"]["id"]
            fetch_ids = [item["acquisition"]["fetch_id"] for item in acquisition["results"]]
            parse_list = _decode(
                await client.call_tool(
                    "parsed_list", {"project_id": project_id, "limit": 1, "offset": 0}
                )
            )
            assert parse_list["total"] == 2
            assert parse_list["next_offset"] == 1
            thread_search = _decode(
                await client.call_tool(
                    "search_threads",
                    {"project_id": project_id, "thread_key_contains": "1700000001"},
                )
            )
            assert thread_search["total"] == 1
            assert thread_search["items"][0]["thread_key"] == "1700000001"

            search = _decode(
                await client.call_tool(
                    "search_posts",
                    {
                        "project_id": project_id,
                        "scope": "original",
                        "parse_id": thread_parse_id,
                        "number": 7,
                        "trip_contains": "TripA",
                        "uid_contains": "UID7",
                        "limit": 1,
                    },
                )
            )
            assert search["total"] == 1
            assert search["items"][0]["parse_id"] == thread_parse_id
            assert search["items"][0]["body_sample"].startswith("あ")
            listed_parse_search = _decode(
                await client.call_tool(
                    "search_posts",
                    {"project_id": project_id, "scope": "all", "parse_id": article_parse_id},
                )
            )
            assert listed_parse_search["total"] == 2
            assert all(
                item["parse_id"] == article_parse_id for item in listed_parse_search["items"]
            )

            candidate = _decode(
                await client.call_tool(
                    "candidate_add",
                    {
                        "project_id": project_id,
                        "url": _THREAD_URL,
                        "reason": "Fiction fixture source identified for an end-to-end MCP call",
                        "source_parse_id": article_parse_id,
                    },
                )
            )
            candidates = _decode(
                await client.call_tool("candidate_list", {"project_id": project_id})
            )
            assert candidates["total"] == 1
            assert candidates["items"][0]["evidence_count"] == 2
            assert candidate["id"] == candidates["items"][0]["id"]

            matched = _decode(
                await client.call_tool(
                    "match_article",
                    {
                        "project_id": project_id,
                        "article_parse_id": article_parse_id,
                        "candidate_parse_ids": [thread_parse_id],
                    },
                )
            )
            assert matched["summary"]["matched"] == 1
            assert matched["summary"]["unmatched"] == 1
            bulk = _decode(
                await client.call_tool(
                    "match_articles",
                    {
                        "project_id": project_id,
                        "article_parse_ids": [article_parse_id],
                        "thread_parse_ids": [thread_parse_id],
                    },
                )
            )
            assert bulk["items"][0]["status"] == "run_available"
            assert bulk["items"][0]["run_reused"] is True
            assert bulk["items"][0]["summary"]["matched"] == 1
            assert bulk["items"][0]["selected_candidate_parse_ids"] == [thread_parse_id]
            match_page = _decode(
                await client.call_tool(
                    "match_get",
                    {
                        "project_id": project_id,
                        "match_run_id": matched["id"],
                        "limit": 1,
                    },
                )
            )
            assert match_page["candidates"]["total"] == 2
            assert match_page["candidates"]["next_offset"] == 1
            assert match_page["candidates"]["items"][0]["mechanical_status"] == "matched"
            assert match_page["candidates"]["items"][0]["evidence"]["listed_page_offset"] == 0
            assert (
                match_page["candidates"]["items"][0]["evidence"]["observation_evidence"][0][
                    "parse_page_offset"
                ]
                == 0
            )
            match_candidate_id = match_page["candidates"]["items"][0]["id"]
            next_page = _decode(
                await client.call_tool(
                    "match_get",
                    {
                        "project_id": project_id,
                        "match_run_id": matched["id"],
                        "limit": 1,
                        "offset": 1,
                    },
                )
            )
            assert next_page["candidates"]["total"] == 2
            assert next_page["candidates"]["items"][0]["mechanical_status"] == "unmatched"
            matched_page = _decode(
                await client.call_tool(
                    "match_get",
                    {
                        "project_id": project_id,
                        "match_run_id": matched["id"],
                        "mechanical_status": "matched",
                    },
                )
            )
            assert matched_page["candidates"]["total"] == 1
            assert matched_page["candidates"]["items"][0]["id"] == match_candidate_id
            unmatched_page = _decode(
                await client.call_tool(
                    "match_get",
                    {
                        "project_id": project_id,
                        "match_run_id": matched["id"],
                        "listed_post_id": next_page["candidates"]["items"][0]["listed_post_id"],
                        "mechanical_status": "unmatched",
                    },
                )
            )
            assert unmatched_page["candidates"]["total"] == 1
            assert unmatched_page["candidates"]["items"][0]["mechanical_status"] == "unmatched"
            decision = _decode(
                await client.call_tool(
                    "match_decide",
                    {
                        "project_id": project_id,
                        "match_candidate_id": match_candidate_id,
                        "decision": "adopt",
                        "reason": "The fictional body and metadata both match",
                        "actor": "agent",
                    },
                )
            )
            assert decision["revision"] == 1

            identity = _decode(
                await client.call_tool(
                    "author_identity_create",
                    {
                        "project_id": project_id,
                        "label": "Fictional author",
                        "trip_aliases": ["◆TripA"],
                        "evidence": "User provided exact fixture alias",
                        "configured_by": "user",
                        "cap_aliases": [
                            {
                                "provider": "shitaraba",
                                "board_key": "otaku/12973",
                                "exact_name": "michi★",
                                "evidence": "Exact tripless fixture cap observation",
                            }
                        ],
                    },
                )
            )
            identity_page = _decode(
                await client.call_tool("author_identity_list", {"project_id": project_id})
            )
            assert identity_page["total"] == 1
            assert identity_page["items"][0]["id"] == identity["id"]
            assert identity["cap_aliases"][0]["exact_name"] == "michi★"
            classification = _decode(
                await client.call_tool(
                    "classification_create",
                    {
                        "project_id": project_id,
                        "author_identity_id": identity["id"],
                        "thread_parse_ids": [thread_parse_id],
                        "article_parse_ids": [article_parse_id],
                        "selected_match_run_ids": [matched["id"]],
                        "article_coverage": "complete",
                    },
                )
            )
            assert classification["summary"]["target_author_count"] == 1
            assert classification["summary"]["listed_original_post_count"] == 1
            assert classification["summary"]["held_listing_count"] == 1
            run_page = _decode(
                await client.call_tool("classification_run_list", {"project_id": project_id})
            )
            assert run_page["total"] == 1
            run_readback = _decode(
                await client.call_tool(
                    "classification_run_get",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                    },
                )
            )
            assert run_readback["input_fingerprint"] == classification["input_fingerprint"]
            classified_posts = _decode(
                await client.call_tool(
                    "classification_posts",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "actor_status": "target_author",
                        "limit": 10,
                    },
                )
            )
            assert classified_posts["total"] == 1
            classified_post = classified_posts["items"][0]
            assert classified_post["listing_status"] == "listed"
            assert classified_post["work_belonging"] == "target"
            assert "body" not in classified_post
            classified_detail = _decode(
                await client.call_tool(
                    "classification_post_get",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "classification_post_id": classified_post["id"],
                    },
                )
            )
            assert classified_detail["observations"]["total"] == 1
            assert classified_detail["listing_candidates"]["total"] == 1
            assert "body" not in json.dumps(classified_detail, ensure_ascii=False)
            assert (
                len(json.dumps(classified_detail, ensure_ascii=False).encode("utf-8")) < 60 * 1024
            )

            task_args = {
                "project_id": project_id,
                "classification_run_id": classification["id"],
                "classification_post_ids": [classified_post["id"]],
            }
            created_tasks = _decode(await client.call_tool("semantic_task_create", task_args))
            task = created_tasks["items"][0]
            assert task["reused"] is False
            variant = _decode(
                await client.call_tool(
                    "semantic_task_create",
                    {**task_args, "context_window": 1},
                )
            )["items"][0]
            assert variant["id"] != task["id"]
            reused = _decode(await client.call_tool("semantic_task_create", task_args))["items"][0]
            assert reused["id"] == task["id"]
            assert reused["reused"] is True

            task_ids = [task["id"], variant["id"]]
            task_page = _decode(
                await client.call_tool(
                    "semantic_task_get",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "semantic_task_ids": task_ids,
                        "limit": 1,
                        "offset": 0,
                        "body_chars": 1_000,
                    },
                )
            )
            assert task_page["returned"] == 1
            assert task_page["next_offset"] == 1
            task_payload = task_page["items"][0]
            target_context = next(
                item for item in task_payload["context"] if item["relation"] == "target"
            )
            assert len(task_payload["context"]) == 1
            assert target_context["body"] == _BODY[:1_000]
            assert target_context["body_utf8_bytes"] == len(_BODY.encode("utf-8"))
            assert target_context["body_chunk"] == {
                "offset": 0,
                "returned_chars": 1_000,
                "total_chars": len(_BODY),
                "next_offset": 1_000,
                "complete": False,
            }
            next_ref = target_context["next_parsed_get_reference"]
            assert next_ref["parse_id"] == thread_parse_id
            assert next_ref["offset"] == target_context["ordinal"] - 1
            assert next_ref["limit"] == 1
            assert next_ref["body_offset"] == 1_000
            assert len(json.dumps(task_page, ensure_ascii=False).encode("utf-8")) <= 60 * 1024

            body_parts = [target_context["body"]]
            chunk_offset = target_context["body_chunk"]["next_offset"]
            final_chunk: dict[str, Any] = target_context["body_chunk"]
            while chunk_offset is not None:
                chunk_page = _decode(
                    await client.call_tool(
                        "semantic_task_get",
                        {
                            "project_id": project_id,
                            "classification_run_id": classification["id"],
                            "semantic_task_ids": [task["id"]],
                            "body_offset": chunk_offset,
                            "body_chars": 1_000,
                        },
                    )
                )
                chunk_context = chunk_page["items"][0]["context"][0]
                final_chunk = chunk_context["body_chunk"]
                returned_body = chunk_context["body"]
                assert final_chunk["offset"] == chunk_offset
                assert final_chunk["returned_chars"] == len(returned_body)
                assert returned_body == _BODY[chunk_offset : chunk_offset + len(returned_body)]
                body_parts.append(returned_body)
                chunk_offset = final_chunk["next_offset"]
            assert "".join(body_parts) == _BODY
            assert final_chunk["complete"] is True
            assert final_chunk["next_offset"] is None

            zero_body_page = _decode(
                await client.call_tool(
                    "semantic_task_get",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "semantic_task_ids": [task["id"]],
                        "body_offset": 1_000,
                        "body_chars": 0,
                    },
                )
            )
            zero_body_context = zero_body_page["items"][0]["context"][0]
            assert zero_body_context["body"] == ""
            assert zero_body_context["body_chunk"] == {
                "offset": 1_000,
                "returned_chars": 0,
                "total_chars": len(_BODY),
                "next_offset": 1_000,
                "complete": False,
            }
            assert zero_body_context["next_parsed_get_reference"]["body_offset"] == 1_000

            with patch("aaarchive.mcp.tools._MAX_RESPONSE_BYTES", 6 * 1024):
                size_limited_page = _decode(
                    await client.call_tool(
                        "semantic_task_get",
                        {
                            "project_id": project_id,
                            "classification_run_id": classification["id"],
                            "semantic_task_ids": [task["id"]],
                            "limit": 1,
                            "body_chars": 1_000,
                        },
                    )
                )
            assert size_limited_page["body_chars_per_context"] < 1_000
            assert size_limited_page["body_chars_per_context"] > 0
            assert size_limited_page["returned"] == 1
            assert size_limited_page["max_response_bytes"] == 6 * 1024
            compact_page = json.dumps(size_limited_page, ensure_ascii=False, separators=(",", ":"))
            assert len(compact_page.encode("utf-8")) <= 6 * 1024
            for size_limited_task in size_limited_page["items"]:
                size_limited_context = size_limited_task["context"][0]
                size_limited_body = size_limited_context["body"]
                size_limited_chunk = size_limited_context["body_chunk"]
                assert size_limited_body == _BODY[: len(size_limited_body)]
                assert size_limited_chunk["offset"] == 0
                assert size_limited_chunk["returned_chars"] == len(size_limited_body)
                assert size_limited_chunk["total_chars"] == len(_BODY)
                assert size_limited_chunk["next_offset"] == len(size_limited_body)
                assert size_limited_chunk["complete"] is False

            second_task_page = _decode(
                await client.call_tool(
                    "semantic_task_get",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "semantic_task_ids": task_ids,
                        "limit": 1,
                        "offset": 1,
                        "body_chars": 0,
                    },
                )
            )
            assert second_task_page["items"][0]["id"] == variant["id"]
            assert second_task_page["items"][0]["context"][0]["body"] == ""

            continuation = _decode(await client.call_tool("parsed_get", next_ref))
            continuation_body = continuation["page"]["posts"][0]["body"]
            assert continuation_body == _BODY[1_000 : 1_000 + len(continuation_body)]
            assert continuation["body_chunk"]["offset"] == 1_000
            target_ref = {
                "parse_id": target_context["parse_id"],
                "ordinal": target_context["ordinal"],
                "post_observation_id": target_context["post_observation_id"],
            }
            result_payload = {
                "task_id": task["id"],
                "task_fingerprint": task["task_fingerprint"],
                "work_belonging": "target",
                "work_reason": "Fixture context describes the target work.",
                "post_kind": "main",
                "kind_reason": "The post contains the fictional story passage.",
                "evidence_refs": [target_ref],
                "actor_label": "fixture-agent",
                "agent_profile": "external-agent-v1",
            }
            first_submit = _decode(
                await client.call_tool(
                    "semantic_results_submit",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "results": [result_payload],
                    },
                )
            )["items"][0]
            repeated_submit = _decode(
                await client.call_tool(
                    "semantic_results_submit",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "results": [result_payload],
                    },
                )
            )["items"][0]
            assert first_submit["id"] == repeated_submit["id"]
            assert repeated_submit["reused"] is True
            task_status = _decode(
                await client.call_tool(
                    "semantic_tasks",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "result_status": "submitted",
                    },
                )
            )
            assert task_status["total"] == 1
            result_readback = _decode(
                await client.call_tool(
                    "semantic_results",
                    {
                        "project_id": project_id,
                        "classification_run_id": classification["id"],
                        "task_id": task["id"],
                    },
                )
            )
            assert result_readback["total"] == 1
            assert result_readback["items"][0]["work_belonging"] == "target"

            curation_order = [
                {
                    "parse_id": article_parse_id,
                    "order_state": "provisional",
                    "order_source": "agent",
                    "evidence": "fictional caller-supplied sequence",
                }
            ]
            curation_args = {
                "project_id": project_id,
                "classification_run_id": classification["id"],
                "semantic_result_ids": [first_submit["id"]],
                "article_order": curation_order,
                "actor_label": "fixture-agent",
            }
            created_curation = _decode(await client.call_tool("curation_create", curation_args))
            reused_curation = _decode(await client.call_tool("curation_create", curation_args))
            assert created_curation["reused"] is False
            assert reused_curation["id"] == created_curation["id"]
            assert reused_curation["reused"] is True
            curation_reviews = _decode(
                await client.call_tool(
                    "curation_reviews",
                    {"project_id": project_id, "curation_run_id": created_curation["id"]},
                )
            )
            assert curation_reviews["total"] == 0
            curation_list = _decode(
                await client.call_tool("curation_list", {"project_id": project_id})
            )
            assert curation_list["total"] == 1
            curation_status = _decode(
                await client.call_tool(
                    "curation_get",
                    {"project_id": project_id, "curation_run_id": created_curation["id"]},
                )
            )
            episode_page = _decode(
                await client.call_tool(
                    "episode_list",
                    {"project_id": project_id, "curation_run_id": created_curation["id"]},
                )
            )
            assert episode_page["total"] == 1
            episode = episode_page["items"][0]
            episode_detail = _decode(
                await client.call_tool(
                    "episode_get",
                    {
                        "project_id": project_id,
                        "curation_run_id": created_curation["id"],
                        "episode_id": episode["id"],
                    },
                )
            )
            assert episode_detail["items"]["total"] == 2
            candidates = _decode(
                await client.call_tool(
                    "curation_candidates",
                    {"project_id": project_id, "curation_run_id": created_curation["id"]},
                )
            )
            assert candidates["total"] == 0
            curation_item = episode_detail["items"]["items"][0]
            edit_args = {
                "project_id": project_id,
                "curation_run_id": created_curation["id"],
                "expected_revision": 0,
                "actor_label": "fixture-agent",
                "operations": [
                    {
                        "type": "items_update",
                        "item_ids": [curation_item["id"]],
                        "acceptance": "included",
                        "role": "main",
                        "section": "main",
                        "reason": "fictional reviewed inclusion",
                    }
                ],
            }
            revision = _decode(await client.call_tool("curation_apply", edit_args))
            replay_revision = _decode(await client.call_tool("curation_apply", edit_args))
            assert revision["revision"] == 1
            assert replay_revision["reused"] is True
            failed_batch = await client.call_tool(
                "curation_apply",
                {
                    "project_id": project_id,
                    "curation_run_id": created_curation["id"],
                    "expected_revision": 1,
                    "actor_label": "fixture-agent",
                    "operations": [
                        {
                            "type": "items_update",
                            "item_ids": [curation_item["id"]],
                            "acceptance": "excluded",
                            "reason": "fictional earlier edit",
                        },
                        {
                            "type": "items_update",
                            "item_ids": [curation_item["id"]],
                            "acceptance": "invalid",
                            "reason": "fictional invalid edit",
                        },
                    ],
                },
            )
            assert failed_batch.is_error
            error_text = "\n".join(
                str(getattr(block, "text", "")) for block in failed_batch.content
            )
            assert "Error executing tool curation_apply" in error_text
            assert "operation index 1" in error_text
            assert "type=items_update" in error_text
            assert "acceptance" in error_text
            assert "Traceback" not in error_text
            assert "D:\\" not in error_text
            batch_error = await client.call_tool(
                "curation_apply",
                {
                    "project_id": project_id,
                    "curation_run_id": created_curation["id"],
                    "expected_revision": 1,
                    "actor_label": "fixture-agent",
                    "operations": [],
                },
            )
            assert batch_error.is_error
            batch_error_text = "\n".join(
                str(getattr(block, "text", "")) for block in batch_error.content
            )
            assert "operations requires 1-200 entries" in batch_error_text
            assert "operation index" not in batch_error_text
            current_curation = _decode(
                await client.call_tool(
                    "curation_get",
                    {"project_id": project_id, "curation_run_id": created_curation["id"]},
                )
            )
            assert current_curation["current_revision"] == 1
            projection = _decode(
                await client.call_tool(
                    "curation_projection",
                    {
                        "project_id": project_id,
                        "curation_run_id": created_curation["id"],
                        "body_item_id": curation_item["id"],
                        "body_chars": 30,
                    },
                )
            )
            assert projection["items"][0]["acceptance"] == "included"
            assert projection["body_chunk"]["returned_chars"] == len(
                projection["body_chunk"]["text"]
            )
            assert curation_status["current_revision"] == 0
            progress = _decode(
                await client.call_tool(
                    "curation_progress",
                    {"project_id": project_id, "curation_run_id": created_curation["id"]},
                )
            )
            assert progress["current_revision"] == 1

            body_page = _decode(
                await client.call_tool(
                    "parsed_get",
                    {
                        "project_id": project_id,
                        "parse_id": article_parse_id,
                        "limit": 1,
                        "include_body": True,
                        "body_chars": 5_000,
                    },
                )
            )
            body_chunk = body_page["page"]["posts"][0]["body"]
            assert len(body_chunk) == 5_000
            assert body_page["body_chunk"]["next_offset"] == 5_000
            assert len(json.dumps(body_page, ensure_ascii=False).encode("utf-8")) <= 60 * 1024
            body_page_2 = _decode(
                await client.call_tool(
                    "parsed_get",
                    {
                        "project_id": project_id,
                        "parse_id": article_parse_id,
                        "limit": 1,
                        "include_body": True,
                        "body_offset": 5_000,
                        "body_chars": 5_000,
                    },
                )
            )
            assert body_page_2["page"]["posts"][0]["body"] == _BODY[5_000:10_000]
            assert body_page_2["body_chunk"]["offset"] == 5_000

            status = _decode(await client.call_tool("discovery_status", {"project_id": project_id}))
            assert status["candidate_count"] == 1
            assert status["match_run_count"] == 1
            assert fetch_ids[0] != fetch_ids[1]

            partial = _decode(
                await client.call_tool(
                    "acquire_parse",
                    {
                        "project_id": project_id,
                        "urls": [_PARTIAL_THREAD_URL],
                        "page_kind": "thread",
                    },
                )
            )
            assert partial["results"][0]["status"] == "partial"
            assert partial["status"] == "partial"
            mixed = _decode(
                await client.call_tool(
                    "acquire_parse",
                    {
                        "project_id": project_id,
                        "urls": [_ARTICLE_URL, _PARTIAL_THREAD_URL],
                    },
                )
            )
            assert [item["status"] for item in mixed["results"]] == ["succeeded", "partial"]
            assert mixed["status"] == "partial"

            failed = _decode(
                await client.call_tool(
                    "acquire_parse", {"project_id": project_id, "urls": [_FAILED_URL]}
                )
            )
            assert failed["results"][0]["status"] == "failed"
            assert failed["results"][0]["acquisition"]["error_kind"] == "http_status"

            unsupported = _decode(
                await client.call_tool(
                    "acquire_parse", {"project_id": project_id, "urls": [_UNKNOWN_URL]}
                )
            )
            assert unsupported["results"][0]["status"] == "unsupported"

            for index in range(20):
                long_url = f"https://example.com/{index}/" + ("x" * 4_000)
                added = await client.call_tool(
                    "source_add",
                    {"project_id": project_id, "url": long_url, "kind": "unknown"},
                )
                assert not added.is_error
            oversized = _decode(
                await client.call_tool("source_list", {"project_id": project_id, "limit": 50})
            )
            assert oversized["status"] == "response_limited"

    assert calls == [
        _ARTICLE_URL,
        _THREAD_URL,
        _PARTIAL_THREAD_URL,
        _FAILED_URL,
        _UNKNOWN_URL,
    ]
    await mcp_lifespan.__aexit__(None, None, None)


def test_public_url_policy_rejects_internal_addresses_and_redirects(tmp_path: Path) -> None:
    policy = PublicURLPolicy(
        resolver=lambda host, _port: ("10.2.3.4",) if host == "example.com" else ("93.184.216.34",)
    )
    with pytest.raises(InputValidationError):
        policy.validate("http://127.0.0.1:8000/private")
    with pytest.raises(InputValidationError):
        policy.validate("https://example.com/private")
    for internal_url in (
        "http://[::1]:8000/private",
        "http://[fe80::1]/private",
        "http://169.254.20.10/private",
    ):
        with pytest.raises(InputValidationError):
            policy.validate(internal_url)

    requested: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(
            302,
            headers={"location": "http://127.0.0.1:9000/metadata"},
            request=request,
        )

    workspace = Workspace.init(tmp_path / "workspace", "redirect fixture")
    with AcquisitionService(
        workspace,
        transport=httpx.MockTransport(redirect),
        request_interval_seconds=0,
        sleep=lambda _seconds: None,
        url_validator=lambda url: PublicURLPolicy(
            resolver=lambda _host, _port: ("93.184.216.34",)
        ).validate(url),
    ) as service:
        result = service.acquire_url("https://example.com/start")
    assert result.status == "failed"
    assert result.error_kind == "unsafe_destination"
    assert requested == ["https://example.com/start"]


def test_mcp_settings_require_token_roots_and_loopback_host(tmp_path: Path) -> None:
    settings = MCPSettings.from_environment(
        environ={
            "AAARCHIVE_MCP_TOKEN": _TOKEN,
            "AAARCHIVE_WORKSPACE_ROOTS": str(tmp_path),
        }
    )
    assert settings.host == "127.0.0.1"
    assert settings.port == 8765
    assert settings.oauth is None
    oauth_settings = MCPSettings.from_environment(
        environ={
            "AAARCHIVE_WORKSPACE_ROOTS": str(tmp_path),
            "AAARCHIVE_MCP_OAUTH_ISSUER_URL": "https://issuer.example.test/",
            "AAARCHIVE_MCP_OAUTH_RESOURCE_URL": "https://mcp.example.test/mcp",
            "AAARCHIVE_MCP_OAUTH_JWKS_URL": "https://issuer.example.test/jwks",
            "AAARCHIVE_MCP_OAUTH_AUDIENCE": "aaarchive-resource",
        }
    )
    assert oauth_settings.token is None
    assert oauth_settings.oauth is not None
    assert oauth_settings.oauth.required_scopes == ("aaarchive",)
    with pytest.raises(InputValidationError):
        MCPSettings.from_environment(environ={"AAARCHIVE_WORKSPACE_ROOTS": str(tmp_path)})
    with pytest.raises(InputValidationError):
        MCPSettings.from_environment(
            port=0,
            environ={
                "AAARCHIVE_MCP_TOKEN": _TOKEN,
                "AAARCHIVE_WORKSPACE_ROOTS": str(tmp_path),
            },
        )
    with pytest.raises(InputValidationError):
        MCPSettings.from_environment(
            host="0.0.0.0",
            environ={
                "AAARCHIVE_MCP_TOKEN": _TOKEN,
                "AAARCHIVE_WORKSPACE_ROOTS": str(tmp_path),
            },
        )


def test_oauth_mcp_advertises_protected_resource_and_rejects_missing_token(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_oauth_metadata(tmp_path))


async def _exercise_oauth_metadata(tmp_path: Path) -> None:
    oauth = OAuthJWTConfig(
        "https://issuer.example.test/",
        "https://mcp.example.test/mcp",
        "https://issuer.example.test/jwks",
        "aaarchive-resource",
        ("aaarchive",),
    )
    server = MCPToolset(ProjectRegistry((tmp_path,)), oauth=oauth).build_server()
    tools = await server.list_tools()
    assert tools
    assert all(
        tool.meta == {"securitySchemes": [{"type": "oauth2", "scopes": ["aaarchive"]}]}
        for tool in tools
    )
    app = build_http_app(server, token=None, allowed_hosts=("127.0.0.1", "127.0.0.1:*"))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        trust_env=False,
    ) as client:
        metadata = await client.get("/.well-known/oauth-protected-resource/mcp")
        denied = await client.get("/mcp")
    assert metadata.status_code == 200
    assert metadata.json()["authorization_servers"] == [oauth.issuer_url]
    assert metadata.json()["resource"] == oauth.resource_server_url
    assert denied.status_code == 401
    assert "resource_metadata=" in denied.headers.get("www-authenticate", "")


def _decode(result: Any) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert len(result.content) == 1
    serialized = result.content[0].text
    assert len(serialized.encode("utf-8")) <= 60 * 1024
    decoded = json.loads(serialized)
    assert isinstance(decoded, dict)
    return decoded
