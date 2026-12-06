import asyncio
import hashlib
import json
from pathlib import Path
from typing import cast

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette
from test_curation import _fixture, _order

from aaarchive.curation.novel_export import NovelExportService
from aaarchive.curation.service import CurationService
from aaarchive.database import connect_database
from aaarchive.errors import InputValidationError
from aaarchive.mcp.projects import ProjectRegistry
from aaarchive.mcp.server import build_http_app
from aaarchive.mcp.tools import MCPToolset
from aaarchive.workspace import Workspace


def _setup(
    root: Path, body: str, *, include_supplement: bool = True
) -> tuple[Workspace, int, int, int, int]:
    workspace = _fixture(root)
    with connect_database(workspace.db_path) as connection:
        connection.execute("UPDATE post_observations SET body=? WHERE id=1", (body,))
        connection.commit()
    service = CurationService(workspace)
    run = service.create(
        classification_run_id=1,
        semantic_result_ids=(1, 2),
        article_order=_order(),
    )
    with connect_database(workspace.db_path) as connection:
        items = {
            int(row["listed_post_id"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, listed_post_id FROM curation_items "
                "WHERE curation_run_id=? AND listed_post_id IS NOT NULL",
                (run.id,),
            )
        }
        unlisted_id = int(
            connection.execute(
                "SELECT id FROM curation_items WHERE curation_run_id=? "
                "AND classification_post_id=203",
                (run.id,),
            ).fetchone()[0]
        )
        episode_id = int(
            connection.execute(
                "SELECT id FROM curation_episodes WHERE curation_run_id=? "
                "AND source_article_parse_id=2",
                (run.id,),
            ).fetchone()[0]
        )
    operations: list[dict[str, object]] = [
        {
            "type": "items_update",
            "item_ids": [items[101]],
            "acceptance": "included",
            "role": "main",
            "section": "main",
            "reason": "fixture main post",
        },
    ]
    if include_supplement:
        operations.extend(
            [
                {
                    "type": "items_move",
                    "item_ids": [unlisted_id],
                    "episode_id": episode_id,
                    "section": "supplement",
                    "role": "other",
                    "acceptance": "included",
                    "reason": "fixture supplementary post",
                },
                {
                    "type": "items_update",
                    "item_ids": [unlisted_id],
                    "role": "bonus",
                    "reason": "fixture bonus role",
                },
            ]
        )
    service.apply(
        curation_run_id=run.id,
        expected_revision=0,
        actor_label="fixture-agent",
        operations=operations,
    )
    return workspace, run.id, episode_id, items[101], unlisted_id


@pytest.mark.unit
def test_episode_page_groups_multiple_items_with_revision_and_span_map(
    tmp_path: Path,
) -> None:
    workspace, run_id, episode_id, _main_id, _supplement_id = _setup(
        tmp_path / "workspace", "fictional first post"
    )

    page = NovelExportService(workspace).episode_page(
        run_id,
        episode_id,
        expected_revision=1,
        item_limit=10,
        byte_budget=48_000,
    )

    assert page["revision"] == 1
    assert page["total_items"] == 2
    items = cast(list[dict[str, object]], page["items"])
    assert [item["section"] for item in items] == [
        "main",
        "supplement",
    ]
    assert items[1]["role"] == "bonus"
    assert page["next_cursor"] is None
    assert len(json.dumps(page, ensure_ascii=False).encode("utf-8")) <= 60 * 1024


@pytest.mark.unit
def test_episode_page_reconstructs_a_100k_multibyte_post_without_loss(
    tmp_path: Path,
) -> None:
    body = ("表😀\t\u3000\n" * 15_000) + "末尾  "
    workspace, run_id, episode_id, item_id, _supplement_id = _setup(
        tmp_path / "workspace", body, include_supplement=False
    )
    source_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    CurationService(workspace).apply(
        curation_run_id=run_id,
        expected_revision=1,
        actor_label="fixture-agent",
        operations=(
            {
                "type": "item_spans_set",
                "item_id": item_id,
                "body_sha256": source_sha,
                "spans": [
                    {"start_cp": 0, "end_cp": 10},
                    {"start_cp": 20, "end_cp": len(body) - 2},
                ],
            },
        ),
    )
    expected_text = body[:10] + body[20:-2]
    expected_sha = hashlib.sha256(expected_text.encode("utf-8")).hexdigest()
    expected_revision = 2
    item_offset = 0
    body_offset = 0
    chunks: list[str] = []
    page_count = 0
    while True:
        page = NovelExportService(workspace).episode_page(
            run_id,
            episode_id,
            expected_revision=expected_revision,
            item_offset=item_offset,
            body_offset=body_offset,
            item_limit=4,
            byte_budget=48_000,
        )
        page_count += 1
        encoded = json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert len(encoded) <= 60 * 1024
        entries = cast(list[dict[str, object]], page["items"])
        assert len(entries) == 1
        entry = entries[0]
        assert entry["item_id"] == item_id
        assert entry["source_sha256"] == source_sha
        body_chunk = cast(dict[str, object], entry["body_chunk"])
        assert body_chunk["sha256"] == expected_sha
        assert body_chunk["offset"] == body_offset
        chunks.append(str(body_chunk["text"]))
        span_map = cast(list[dict[str, object]], entry["span_map"])
        assert span_map[0]["effective_start_cp"] == 0
        assert span_map[0]["source_start_cp"] == 0
        assert span_map[0]["source_end_cp"] == 10
        assert span_map[0]["effective_end_cp"] == 10
        assert span_map[1]["source_start_cp"] == 20
        assert span_map[1]["effective_start_cp"] == 10
        assert span_map[1]["effective_end_cp"] == len(expected_text)
        cursor = page["next_cursor"]
        if cursor is None:
            break
        next_cursor = cast(dict[str, int], cursor)
        item_offset = next_cursor["item_offset"]
        body_offset = next_cursor["body_offset"]
    assert page_count > 2
    assert "".join(chunks) == expected_text


@pytest.mark.unit
def test_episode_page_rejects_a_revision_changed_between_pages(tmp_path: Path) -> None:
    workspace, run_id, episode_id, item_id, _supplement_id = _setup(
        tmp_path / "workspace", "fictional long body " * 10_000, include_supplement=False
    )
    first = NovelExportService(workspace).episode_page(
        run_id, episode_id, expected_revision=1, byte_budget=2_000
    )
    assert first["next_cursor"] is not None
    CurationService(workspace).apply(
        curation_run_id=run_id,
        expected_revision=1,
        actor_label="fixture-agent",
        operations=(
            {
                "type": "items_update",
                "item_ids": [item_id],
                "acceptance": "included",
                "role": "main",
                "section": "main",
                "reason": "fixture changed after first page",
            },
        ),
    )
    cursor = cast(dict[str, int], first["next_cursor"])
    with pytest.raises(InputValidationError, match="does not match current revision"):
        NovelExportService(workspace).episode_page(
            run_id,
            episode_id,
            expected_revision=1,
            item_offset=cursor["item_offset"],
            body_offset=cursor["body_offset"],
            byte_budget=2_000,
        )


@pytest.mark.integration
def test_mcp_reads_a_revision_pinned_episode_page(tmp_path: Path) -> None:
    asyncio.run(_exercise_mcp_episode_page(tmp_path))


async def _exercise_mcp_episode_page(tmp_path: Path) -> None:
    allowed_root = tmp_path / "allowed"
    workspace, run_id, episode_id, _item_id, _supplement_id = _setup(
        allowed_root / "fiction", "fictional MCP body"
    )
    token = "fixture-export-token"
    server = MCPToolset(ProjectRegistry((allowed_root,))).build_server()
    app = build_http_app(server, token=token)
    mcp_app = cast(Starlette, app.inner)
    transport = httpx2.ASGITransport(app=app)
    lifespan = mcp_app.router.lifespan_context(mcp_app)
    await lifespan.__aenter__()
    try:
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
            trust_env=False,
        ) as http_client:
            async with Client(
                streamable_http_client("http://127.0.0.1/mcp", http_client=http_client)
            ) as client:
                tool_names = {tool.name for tool in (await client.list_tools()).tools}
                assert "novel_episode_page" in tool_names
                response = await client.call_tool(
                    "novel_episode_page",
                    {
                        "project_id": workspace.project.id,
                        "curation_run_id": run_id,
                        "episode_id": episode_id,
                        "expected_revision": 1,
                        "item_limit": 10,
                        "byte_budget": 48_000,
                    },
                )
                assert not response.is_error
                text = next(block.text for block in response.content if block.type == "text")
                payload = json.loads(text)
                assert payload["revision"] == 1
                assert len(payload["items"]) == 2
                assert len(text.encode("utf-8")) <= 60 * 1024
    finally:
        await lifespan.__aexit__(None, None, None)
