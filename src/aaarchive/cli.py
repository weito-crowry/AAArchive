"""AAArchiveのJSON CLI。"""

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from aaarchive import __version__
from aaarchive.acquisition import AcquisitionService
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.links import LinkFilter, LinkService
from aaarchive.parsing.models import ParsePage
from aaarchive.parsing.registry import default_adapter_registry
from aaarchive.parsing.repository import ParseRepository
from aaarchive.parsing.service import ParseService
from aaarchive.workspace import Workspace, migrate_workspace

_PAGE_KINDS = ("board_index", "thread", "aggregator_index", "aggregator_article", "unknown")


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
            "schema_version": 3,
        }, 0
    if arguments.command == "adapters" and arguments.adapter_command == "list":
        adapters = default_adapter_registry().list_adapters()
        return {"status": "succeeded", "adapters": [asdict(adapter) for adapter in adapters]}, 0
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
