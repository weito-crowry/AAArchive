"""AAArchiveのJSON CLI。"""

import argparse
import json
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from aaarchive import __version__
from aaarchive.acquisition import AcquisitionService
from aaarchive.curation.novel_export import NovelExportService
from aaarchive.curation.service import MAX_ARTICLE_ORDER, CurationService
from aaarchive.database import SCHEMA_VERSION
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.links import LinkFilter, LinkService
from aaarchive.parsing.models import ParsePage
from aaarchive.parsing.registry import default_adapter_registry
from aaarchive.parsing.repository import ParseRepository
from aaarchive.parsing.service import ParseService
from aaarchive.workspace import Workspace, migrate_workspace

_PAGE_KINDS = ("board_index", "thread", "aggregator_index", "aggregator_article", "unknown")
_MAX_CURATION_RESPONSE_BYTES = 60 * 1024
_MAX_CURATION_PAGE_BYTES = _MAX_CURATION_RESPONSE_BYTES - 1024


def create_acquisition_service(workspace: Workspace) -> AcquisitionService:
    """CLIと同じ中核サービスを利用する。テストではHTTP transportを差し替える。"""
    return AcquisitionService(workspace)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aaarchive", description="AAArchive")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    project = commands.add_parser("project", help="作品workspaceを管理する")
    project_commands = project.add_subparsers(dest="project_command", required=True)
    project_init = project_commands.add_parser("init", help="workspaceを作成する")
    project_init.add_argument("--workspace", type=Path, required=True)
    project_init.add_argument("--name", required=True)
    project_status = project_commands.add_parser("status", help="workspaceの状態を表示する")
    project_status.add_argument("--workspace", type=Path, required=True)
    project_migrate = project_commands.add_parser("migrate", help="workspace schemaを明示移行する")
    project_migrate.add_argument("--workspace", type=Path, required=True)

    adapters = commands.add_parser("adapters", help="サイト解析adapterを表示する")
    adapter_commands = adapters.add_subparsers(dest="adapter_command", required=True)
    adapter_commands.add_parser("list", help="登録済みadapterを表示する")

    parse = commands.add_parser("parse", help="保存済みfetchを解析する")
    parse.add_argument("--workspace", type=Path, required=True)
    parse.add_argument("--fetch-id", type=int, required=True)
    parse.add_argument("--kind", "--page-kind", dest="page_kind", choices=_PAGE_KINDS)
    parse.add_argument("--adapter")
    parse.add_argument("--encoding")
    parse.add_argument("--refresh", action="store_true")

    parsed = commands.add_parser("parsed", help="保存済み解析結果を読み取る")
    parsed_commands = parsed.add_subparsers(dest="parsed_command", required=True)
    parsed_list = parsed_commands.add_parser("list", help="解析結果をページング表示する")
    parsed_list.add_argument("--workspace", type=Path, required=True)
    parsed_list.add_argument("--fetch-id", type=int)
    _add_page_arguments(parsed_list)
    parsed_show = parsed_commands.add_parser("show", help="解析結果をページング表示する")
    parsed_show.add_argument("--workspace", type=Path, required=True)
    parsed_show.add_argument("--parse-id", type=int, required=True)
    _add_page_arguments(parsed_show)
    parsed_show.add_argument("--include-body", action="store_true")

    curation = commands.add_parser("curation", help="episode curationを管理する")
    curation_commands = curation.add_subparsers(dest="curation_command", required=True)
    curation_create = curation_commands.add_parser(
        "create",
        help=f"明示入力からsnapshotを作る（article_order最大{MAX_ARTICLE_ORDER}件）",
    )
    curation_create.add_argument("--workspace", type=Path, required=True)
    curation_create.add_argument("--input-json", type=Path, required=True)
    curation_list = curation_commands.add_parser("list", help="curationをページング表示する")
    curation_list.add_argument("--workspace", type=Path, required=True)
    _add_page_arguments(curation_list)
    curation_get = curation_commands.add_parser("get", help="curation summaryを表示する")
    curation_get.add_argument("--workspace", type=Path, required=True)
    curation_get.add_argument("--curation-run-id", type=int, required=True)
    episodes = curation_commands.add_parser("episodes", help="episodeをページング表示する")
    episodes.add_argument("--workspace", type=Path, required=True)
    episodes.add_argument("--curation-run-id", type=int, required=True)
    _add_page_arguments(episodes)
    episode = curation_commands.add_parser("episode", help="episodeと掲載行を表示する")
    episode.add_argument("--workspace", type=Path, required=True)
    episode.add_argument("--curation-run-id", type=int, required=True)
    episode.add_argument("--episode-id", type=int, required=True)
    _add_page_arguments(episode)
    candidates = curation_commands.add_parser("candidates", help="未割当・保留候補を表示する")
    candidates.add_argument("--workspace", type=Path, required=True)
    candidates.add_argument("--curation-run-id", type=int, required=True)
    candidates.add_argument("--acceptance", choices=("included", "excluded", "pending"))
    candidates.add_argument("--eligibility", choices=("candidate", "held", "unknown"))
    candidates.add_argument("--actor-status", choices=("target_author", "other_author", "unknown"))
    candidates.add_argument("--listing-status", choices=("listed", "not_listed", "unknown"))
    candidates.add_argument(
        "--work-belonging", choices=("target", "other_work", "unrelated", "unknown")
    )
    candidates.add_argument(
        "--post-kind",
        choices=(
            "main",
            "title",
            "bonus",
            "correction",
            "setting",
            "notice",
            "chat",
            "reader",
            "unknown",
        ),
    )
    _add_page_arguments(candidates)
    reviews = curation_commands.add_parser("reviews", help="訂正・補足・作者例外を表示する")
    reviews.add_argument("--workspace", type=Path, required=True)
    reviews.add_argument("--curation-run-id", type=int, required=True)
    reviews.add_argument("--review-kind", choices=("relation", "author_override"))
    reviews.add_argument(
        "--status",
        choices=("pending", "applied", "rejected", "active", "superseded", "stale"),
    )
    reviews.add_argument(
        "--relation-type",
        choices=("correction", "supplement", "duplicate", "intro_reference"),
    )
    reviews.add_argument("--classification-post-id", type=int)
    _add_page_arguments(reviews)
    curation_apply = curation_commands.add_parser("apply", help="revision付きbatch editを適用する")
    curation_apply.add_argument("--workspace", type=Path, required=True)
    curation_apply.add_argument("--input-json", type=Path, required=True)
    projection = curation_commands.add_parser("projection", help="current projectionを表示する")
    projection.add_argument("--workspace", type=Path, required=True)
    projection.add_argument("--curation-run-id", type=int, required=True)
    projection.add_argument("--episode-id", type=int)
    projection.add_argument("--body-item-id", type=int)
    projection.add_argument("--body-offset", type=int, default=0)
    projection.add_argument("--body-chars", type=int, default=0)
    _add_page_arguments(projection)
    curation_export = curation_commands.add_parser(
        "export", help="revisionを指定して小説化用JSONをexportする"
    )
    curation_export.add_argument("--workspace", type=Path, required=True)
    curation_export.add_argument("--curation-run-id", type=int, required=True)
    curation_export.add_argument("--expected-revision", type=int, required=True)
    curation_export.add_argument("--episode-id", type=int)
    curation_export.add_argument("--output", type=Path, required=True)
    curation_progress = curation_commands.add_parser(
        "progress", help="curationの診断集計を表示する"
    )
    curation_progress.add_argument("--workspace", type=Path, required=True)
    curation_progress.add_argument("--curation-run-id", type=int, required=True)

    source = commands.add_parser("source", help="情報源を管理する")
    source_commands = source.add_subparsers(dest="source_command", required=True)
    source_add = source_commands.add_parser("add", help="情報源URLを登録する")
    source_add.add_argument("--workspace", type=Path, required=True)
    source_add.add_argument("url")
    source_add.add_argument(
        "--kind",
        choices=("aggregator_index", "aggregator_article", "board_index", "thread", "unknown"),
        default="unknown",
    )

    acquire = commands.add_parser("acquire", help="原本を取得または取り込む")
    acquire.add_argument("--workspace", type=Path, required=True)
    acquire.add_argument("url", nargs="?")
    acquire_targets = acquire.add_mutually_exclusive_group()
    acquire_targets.add_argument("--file", type=Path)
    acquire_targets.add_argument("--links-from", type=int)
    acquire.add_argument("--source-url")
    acquire.add_argument("--refresh", action="store_true")
    _add_link_filter_arguments(acquire)

    mcp = commands.add_parser("mcp", help="MCP serverを起動する")
    mcp_commands = mcp.add_subparsers(dest="mcp_command", required=True)
    mcp_serve = mcp_commands.add_parser("serve", help="認証付きStreamable HTTPをloopbackで起動する")
    mcp_serve.add_argument("--host")
    mcp_serve.add_argument("--port", type=int)

    links = commands.add_parser("links", help="保存済みHTMLからリンクを抽出する")
    links.add_argument("--workspace", type=Path, required=True)
    links.add_argument("--fetch-id", type=int, required=True)
    _add_link_filter_arguments(links)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLIを実行し、JSON結果をstdoutへ、診断をstderrへ分ける。"""
    _configure_stdio()
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.command == "acquire":
        _validate_acquire_arguments(parser, arguments)
    try:
        result, exit_code = _dispatch(arguments)
    except InputValidationError as error:
        _emit_json(
            {
                "status": "invalid",
                "error": {"kind": "input_error", "message": str(error)},
            }
        )
        return 2
    except WorkspaceError as error:
        _emit_json(
            {
                "status": "failed",
                "error": {"kind": "workspace_error", "message": str(error)},
            }
        )
        return 1
    except sqlite3.DatabaseError:
        _emit_json(
            {
                "status": "failed",
                "error": {
                    "kind": "database_error",
                    "message": "Workspace database operation failed.",
                },
            }
        )
        return 1
    except OSError:
        _emit_json(
            {
                "status": "failed",
                "error": {
                    "kind": "filesystem_error",
                    "message": "Workspace filesystem operation failed.",
                },
            }
        )
        return 1
    _emit_json(result)
    return exit_code


def _dispatch(arguments: argparse.Namespace) -> tuple[dict[str, object], int]:
    if arguments.command == "project" and arguments.project_command == "init":
        workspace = Workspace.init(arguments.workspace, arguments.name)
        return {"status": "succeeded", "project": asdict(workspace.project)}, 0
    if arguments.command == "project" and arguments.project_command == "status":
        workspace = Workspace.open(arguments.workspace)
        return {"status": "succeeded", "workspace": asdict(workspace.status())}, 0
    if arguments.command == "project" and arguments.project_command == "migrate":
        migrated = migrate_workspace(arguments.workspace)
        return {
            "status": "succeeded",
            "migrated": migrated,
            "schema_version": SCHEMA_VERSION,
        }, 0
    if arguments.command == "adapters" and arguments.adapter_command == "list":
        adapters = default_adapter_registry().list_adapters()
        return {"status": "succeeded", "adapters": [asdict(adapter) for adapter in adapters]}, 0
    if arguments.command == "curation":
        curation_workspace = Workspace.open(arguments.workspace)
        curation_service = CurationService(curation_workspace)
        if arguments.curation_command == "export":
            export_result = NovelExportService(curation_workspace).export(
                arguments.curation_run_id,
                expected_revision=arguments.expected_revision,
                output_dir=arguments.output,
                episode_id=arguments.episode_id,
            )
            return {"status": "succeeded", **export_result}, 0
        if arguments.curation_command == "create":
            curation_input = _read_json_object(arguments.input_json)
            _require_json_keys(
                curation_input,
                {"classification_run_id", "semantic_result_ids", "article_order"},
                {"actor_label"},
            )
            created_curation = curation_service.create(
                classification_run_id=_json_integer(
                    curation_input["classification_run_id"], "classification_run_id"
                ),
                semantic_result_ids=_json_integer_array(
                    curation_input["semantic_result_ids"], "semantic_result_ids"
                ),
                article_order=_json_object_array(curation_input["article_order"], "article_order"),
                actor_label=_json_string(
                    curation_input.get("actor_label", "external-agent"), "actor_label"
                ),
            )
            return {"status": "succeeded", "curation_run": asdict(created_curation)}, 0
        if arguments.curation_command == "list":
            curation_page = curation_service.list(limit=arguments.limit, offset=arguments.offset)
            return {
                "status": "succeeded",
                **_search_page_payload(
                    curation_page.total,
                    curation_page.limit,
                    curation_page.offset,
                    curation_page.items,
                ),
            }, 0
        if arguments.curation_command == "get":
            return _fit_curation_object(
                {
                    "status": "succeeded",
                    "curation_run": asdict(curation_service.get(arguments.curation_run_id)),
                }
            ), 0
        if arguments.curation_command == "episodes":
            episode_page = curation_service.episodes(
                arguments.curation_run_id, limit=arguments.limit, offset=arguments.offset
            )
            return {
                "status": "succeeded",
                **_search_page_payload(
                    episode_page.total, episode_page.limit, episode_page.offset, episode_page.items
                ),
            }, 0
        if arguments.curation_command == "episode":
            episode_payload = curation_service.episode(
                arguments.curation_run_id,
                arguments.episode_id,
                limit=arguments.limit,
                offset=arguments.offset,
            )
            episode_payload["items"] = _fit_curation_page(
                cast(dict[str, object], episode_payload["items"]),
                maximum_bytes=_MAX_CURATION_PAGE_BYTES - 512,
            )
            return _fit_curation_object(
                {
                    "status": "succeeded",
                    **episode_payload,
                }
            ), 0
        if arguments.curation_command == "candidates":
            candidate_page = curation_service.candidates(
                arguments.curation_run_id,
                limit=arguments.limit,
                offset=arguments.offset,
                acceptance=arguments.acceptance,
                eligibility=arguments.eligibility,
                actor_status=arguments.actor_status,
                listing_status=arguments.listing_status,
                work_belonging=arguments.work_belonging,
                post_kind=arguments.post_kind,
            )
            return {
                "status": "succeeded",
                **_search_page_payload(
                    candidate_page.total,
                    candidate_page.limit,
                    candidate_page.offset,
                    candidate_page.items,
                ),
            }, 0
        if arguments.curation_command == "reviews":
            review_page = curation_service.reviews(
                arguments.curation_run_id,
                limit=arguments.limit,
                offset=arguments.offset,
                review_kind=arguments.review_kind,
                status=arguments.status,
                relation_type=arguments.relation_type,
                classification_post_id=arguments.classification_post_id,
            )
            return {
                "status": "succeeded",
                **_search_page_payload(
                    review_page.total,
                    review_page.limit,
                    review_page.offset,
                    review_page.items,
                ),
            }, 0
        if arguments.curation_command == "apply":
            edit_input = _read_json_object(arguments.input_json)
            _require_json_keys(
                edit_input, {"curation_run_id", "expected_revision", "actor_label", "operations"}
            )
            curation_revision = curation_service.apply(
                curation_run_id=_json_integer(edit_input["curation_run_id"], "curation_run_id"),
                expected_revision=_json_integer(
                    edit_input["expected_revision"], "expected_revision"
                ),
                actor_label=_json_string(edit_input["actor_label"], "actor_label"),
                operations=_json_object_array(edit_input["operations"], "operations"),
            )
            return {"status": "succeeded", "revision": asdict(curation_revision)}, 0
        if arguments.curation_command == "projection":
            projection_data = curation_service.projection(
                arguments.curation_run_id,
                episode_id=arguments.episode_id,
                offset=arguments.offset,
                limit=arguments.limit,
                body_item_id=arguments.body_item_id,
                body_offset=arguments.body_offset,
                body_chars=arguments.body_chars,
            )
            bounded_projection = _fit_curation_projection(projection_data)
            return _fit_curation_object({"status": "succeeded", **bounded_projection}), 0
        if arguments.curation_command == "progress":
            return _fit_curation_object(
                {
                    "status": "succeeded",
                    **curation_service.progress(arguments.curation_run_id),
                }
            ), 0
    if arguments.command == "parse":
        workspace = Workspace.open(arguments.workspace)
        result = ParseService(workspace).parse_fetch(
            arguments.fetch_id,
            page_kind=arguments.page_kind,
            adapter_id=arguments.adapter,
            encoding=arguments.encoding,
            refresh=arguments.refresh,
        )
        repository = ParseRepository(workspace)
        diagnostics = repository.get_diagnostics(result.record.id)
        payload: dict[str, object] = {
            "status": result.record.status,
            "parse": asdict(result.record),
            "reused": result.reused,
            "diagnostics": [asdict(diagnostic) for diagnostic in diagnostics],
        }
        return payload, 0 if result.record.status == "succeeded" else 1
    if arguments.command == "parsed" and arguments.parsed_command == "list":
        workspace = Workspace.open(arguments.workspace)
        records = ParseRepository(workspace).list_parses(
            fetch_id=arguments.fetch_id,
            limit=arguments.limit,
            offset=arguments.offset,
        )
        return {
            "status": "succeeded",
            "parses": [asdict(record) for record in records],
            **_page_metadata(arguments.limit, arguments.offset, len(records)),
        }, 0
    if arguments.command == "parsed" and arguments.parsed_command == "show":
        workspace = Workspace.open(arguments.workspace)
        repository = ParseRepository(workspace)
        record = repository.get_parse(arguments.parse_id)
        if record is None:
            return {"status": "not_found", "parse_id": arguments.parse_id}, 1
        page = repository.get_page(
            arguments.parse_id,
            limit=arguments.limit,
            offset=arguments.offset,
            include_body=arguments.include_body,
        )
        if page is None:
            return {"status": "not_found", "parse_id": arguments.parse_id}, 1
        return {
            "status": "succeeded",
            "parse": asdict(record),
            "page": _page_dict(page, arguments.include_body),
            **_page_metadata(arguments.limit, arguments.offset, _page_item_count(page)),
        }, 0
    if arguments.command == "source" and arguments.source_command == "add":
        workspace = Workspace.open(arguments.workspace)
        seed = workspace.add_source(arguments.url, arguments.kind)
        return {"status": "succeeded", "source": asdict(seed)}, 0
    if arguments.command == "links":
        workspace = Workspace.open(arguments.workspace)
        links_result = LinkService(workspace).query(arguments.fetch_id, _filters(arguments))
        return {"status": "succeeded", **asdict(links_result)}, 0
    if arguments.command == "acquire":
        workspace = Workspace.open(arguments.workspace)
        with create_acquisition_service(workspace) as service:
            if arguments.file is not None:
                import_result = service.import_file(
                    arguments.file,
                    source_url=arguments.source_url,
                    refresh=arguments.refresh,
                )
                return asdict(import_result), 0 if import_result.status == "succeeded" else 1
            if arguments.links_from is not None:
                batch_result = service.acquire_links_from(
                    arguments.links_from,
                    filters=_filters(arguments),
                    refresh=arguments.refresh,
                )
                return asdict(batch_result), 0 if batch_result.status == "succeeded" else 1
            acquisition_result = service.acquire_url(arguments.url, refresh=arguments.refresh)
            return (
                asdict(acquisition_result),
                0 if acquisition_result.status == "succeeded" else 1,
            )
    if arguments.command == "mcp" and arguments.mcp_command == "serve":
        from aaarchive.mcp.server import serve

        serve(host=arguments.host, port=arguments.port)
        return {"status": "stopped"}, 0
    raise InputValidationError("unsupported command")


def _add_link_filter_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--include-url", action="append", default=[])
    parser.add_argument("--exclude-url", action="append", default=[])
    parser.add_argument("--include-text", action="append", default=[])
    parser.add_argument("--exclude-text", action="append", default=[])
    parser.add_argument("--same-host", action="store_true")
    parser.add_argument("--limit", type=int, default=200)


def _add_page_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--offset", type=int, default=0)


def _page_metadata(limit: int, offset: int, returned: int) -> dict[str, int | None]:
    return {
        "limit": limit,
        "offset": offset,
        "returned": returned,
        "next_offset": offset + returned if returned == limit else None,
    }


def _search_page_payload(
    total: int, limit: int, offset: int, items: Sequence[Any]
) -> dict[str, object]:
    return _fit_curation_page(
        {
            "total": total,
            "limit": limit,
            "offset": offset,
            "returned": len(items),
            "next_offset": offset + len(items) if offset + len(items) < total else None,
            "items": [asdict(item) for item in items],
        }
    )


def _fit_curation_page(
    payload: dict[str, object], *, maximum_bytes: int = _MAX_CURATION_PAGE_BYTES
) -> dict[str, object]:
    result = dict(payload)
    items = list(cast(Sequence[object], result.get("items", [])))
    offset = cast(int, result.get("offset", 0))
    total = cast(int, result.get("total", len(items)))
    while True:
        result["items"] = items
        result["returned"] = len(items)
        result["next_offset"] = offset + len(items) if offset + len(items) < total else None
        if _serialized_size(result) <= maximum_bytes:
            return result
        if not items:
            return {
                "status": "response_limited",
                "max_response_bytes": _MAX_CURATION_RESPONSE_BYTES,
                "total": total,
                "limit": result.get("limit"),
                "offset": offset,
                "returned": 0,
                "next_offset": offset,
                "message": (
                    "Reduce the page size or retrieve the item through a narrower operation."
                ),
            }
        items.pop()


def _fit_curation_projection(payload: dict[str, object]) -> dict[str, object]:
    result = dict(payload)
    items = list(cast(Sequence[object], result.get("items", [])))
    offset = cast(int, result.get("offset", 0))
    total = cast(int, result.get("total", len(items)))
    while True:
        result["items"] = items
        result["next_offset"] = offset + len(items) if offset + len(items) < total else None
        if _serialized_size(result) <= _MAX_CURATION_RESPONSE_BYTES:
            return result
        if items:
            items.pop()
            continue
        chunk = result.get("body_chunk")
        if isinstance(chunk, dict) and cast(str, chunk.get("text", "")):
            text = cast(str, chunk["text"])
            chunk["text"] = text[: len(text) // 2]
            chunk["returned_chars"] = len(cast(str, chunk["text"]))
            next_offset = int(chunk.get("offset", 0)) + int(chunk["returned_chars"])
            chunk["next_offset"] = (
                next_offset if next_offset < int(chunk.get("total_chars", 0)) else None
            )
            chunk["size_limited"] = True
            continue
        return {
            "status": "response_limited",
            "max_response_bytes": _MAX_CURATION_RESPONSE_BYTES,
            "message": "Reduce the page size or request a smaller body chunk.",
        }


def _fit_curation_object(payload: dict[str, object]) -> dict[str, object]:
    if _serialized_size(payload) <= _MAX_CURATION_RESPONSE_BYTES:
        return payload
    return {
        "status": "response_limited",
        "max_response_bytes": _MAX_CURATION_RESPONSE_BYTES,
        "message": "Reduce the page size or request one body chunk at a time.",
    }


def _serialized_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _read_json_object(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InputValidationError("input-json must name a readable UTF-8 JSON file") from error
    if not isinstance(value, dict):
        raise InputValidationError("input-json must contain a JSON object")
    return cast(dict[str, object], value)


def _require_json_keys(
    value: Mapping[str, object], required: set[str], optional: set[str] | None = None
) -> None:
    optional_keys = optional or set()
    if not required <= value.keys() or value.keys() - required - optional_keys:
        raise InputValidationError("input-json has missing or unknown fields")


def _json_integer(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise InputValidationError(f"{label} must be an integer")
    return value


def _json_string(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise InputValidationError(f"{label} must be a string")
    return value


def _json_integer_array(value: object, label: str) -> tuple[int, ...]:
    if not isinstance(value, list):
        raise InputValidationError(f"{label} must be an array")
    return tuple(_json_integer(item, label) for item in value)


def _json_object_array(value: object, label: str) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise InputValidationError(f"{label} must be an array of objects")
    return tuple(cast(Mapping[str, object], item) for item in value)


def _page_dict(page: ParsePage, include_body: bool) -> dict[str, object]:
    payload = asdict(page)
    if not include_body:
        for post in payload["posts"]:
            post.pop("body", None)
    return payload


def _page_item_count(page: ParsePage) -> int:
    payload = asdict(page)
    for field in ("posts", "board_entries", "index_entries"):
        entries = payload[field]
        if entries:
            return len(entries)
    return 0


def _filters(arguments: argparse.Namespace) -> LinkFilter:
    return LinkFilter(
        include_url=tuple(arguments.include_url),
        exclude_url=tuple(arguments.exclude_url),
        include_text=tuple(arguments.include_text),
        exclude_text=tuple(arguments.exclude_text),
        same_host=arguments.same_host,
        limit=arguments.limit,
    )


def _validate_acquire_arguments(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
) -> None:
    target_count = sum(
        target is not None for target in (arguments.url, arguments.file, arguments.links_from)
    )
    if target_count != 1:
        parser.error("acquire requires exactly one URL, --file, or --links-from")
    if arguments.source_url is not None and arguments.file is None:
        parser.error("--source-url can only be used with --file")
    has_filters = any(
        (
            arguments.include_url,
            arguments.exclude_url,
            arguments.include_text,
            arguments.exclude_text,
            arguments.same_host,
            arguments.limit != 200,
        )
    )
    if has_filters and arguments.links_from is None:
        parser.error("link filters can only be used with --links-from")


def _emit_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


if __name__ == "__main__":
    raise SystemExit(main())
