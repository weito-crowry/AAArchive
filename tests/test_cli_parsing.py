import json
from pathlib import Path
from typing import Any, cast

import pytest

from aaarchive import cli
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1405436444/"
_THREAD_HTML = """<html><head><title>AA thread</title></head><body>
<dt><a name="1">1</a> Alice ◆Abc123 2024/01/01(月) 12:34:56 ID:U1</dt>
<dd>AA&nbsp;  <br>line two</dd>
</body></html>""".encode()


def _workspace_with_fetch(tmp_path: Path, url: str, content: bytes) -> tuple[Workspace, int]:
    workspace = Workspace.init(tmp_path / "workspace", "CLI parse")
    artifact = RawStore(workspace.root).store(content)
    fetch = workspace.record_fetch(
        source_kind="http",
        requested_url=url,
        final_url=url,
        import_name=None,
        started_at="2026-12-02T00:00:00+00:00",
        finished_at="2026-12-02T00:00:01+00:00",
        status="succeeded",
        artifact=artifact,
        content_type="text/html; charset=utf-8",
        charset_hint="utf-8",
    )
    return workspace, fetch.id


def _json_output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    captured = capsys.readouterr()
    assert captured.err == ""
    return cast(dict[str, Any], json.loads(captured.out))


def test_curation_cli_page_shrinks_and_preserves_continuation() -> None:
    payload = cli._fit_curation_page(
        {
            "total": 9,
            "limit": 3,
            "offset": 5,
            "items": [{"value": "x" * 35_000} for _ in range(3)],
        }
    )

    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(serialized) <= 60 * 1024
    assert isinstance(payload["items"], list)
    assert payload["returned"] == len(payload["items"]) == 1
    assert payload["next_offset"] == 6


def test_curation_candidates_cli_accepts_semantic_filters() -> None:
    arguments = cli.build_parser().parse_args(
        [
            "curation",
            "candidates",
            "--workspace",
            "fixture-workspace",
            "--curation-run-id",
            "1",
            "--work-belonging",
            "target",
            "--post-kind",
            "main",
        ]
    )

    assert arguments.work_belonging == "target"
    assert arguments.post_kind == "main"


def test_adapters_list_and_project_migrate_emit_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "CLI commands")

    assert cli.main(["adapters", "list"]) == 0
    adapters = _json_output(capsys)
    assert adapters["status"] == "succeeded"
    assert {item["adapter_id"] for item in adapters["adapters"]} == {
        "shitaraba",
        "shaberup_wizdom",
        "r401",
        "fc2_yarucha",
        "fc2_yaruonichijou",
        "fc2_yaruyarablog",
        "wordpress_yaruyarablog",
        "yaruobook",
        "yarufox",
    }

    assert cli.main(["project", "migrate", "--workspace", str(workspace.root)]) == 0
    migration = _json_output(capsys)
    assert migration == {"status": "succeeded", "migrated": False, "schema_version": 7}


def test_parse_and_parsed_commands_page_and_opt_in_body(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace, fetch_id = _workspace_with_fetch(tmp_path, _THREAD_URL, _THREAD_HTML)

    assert cli.main(["parse", "--workspace", str(workspace.root), "--fetch-id", str(fetch_id)]) == 0
    parsed = _json_output(capsys)
    parse_id = parsed["parse"]["id"]
    assert parsed["parse"]["status"] == "succeeded"
    assert parsed["reused"] is False

    assert cli.main(["parsed", "list", "--workspace", str(workspace.root)]) == 0
    listing = _json_output(capsys)
    assert len(listing["parses"]) == 1
    assert listing["parses"][0]["id"] == parse_id

    assert (
        cli.main(
            [
                "parsed",
                "show",
                "--workspace",
                str(workspace.root),
                "--parse-id",
                str(parse_id),
                "--limit",
                "1",
            ]
        )
        == 0
    )
    summary = _json_output(capsys)
    post = summary["page"]["posts"][0]
    assert "body" not in post
    assert summary["page"]["title"] == "AA thread"

    assert (
        cli.main(
            [
                "parsed",
                "show",
                "--workspace",
                str(workspace.root),
                "--parse-id",
                str(parse_id),
                "--include-body",
            ]
        )
        == 0
    )
    detailed = _json_output(capsys)
    assert detailed["page"]["posts"][0]["body"] == "AA\u00a0  \nline two"


def test_parse_reports_unsupported_page_and_invalid_adapter_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = "https://example.test/unhandled"
    workspace, fetch_id = _workspace_with_fetch(tmp_path, url, b"<html><body>sample</body></html>")

    assert cli.main(["parse", "--workspace", str(workspace.root), "--fetch-id", str(fetch_id)]) == 1
    unsupported = _json_output(capsys)
    assert unsupported["parse"]["status"] == "unsupported"

    assert (
        cli.main(
            [
                "parse",
                "--workspace",
                str(workspace.root),
                "--fetch-id",
                str(fetch_id),
                "--adapter",
                "missing",
            ]
        )
        == 2
    )
    invalid = _json_output(capsys)
    assert invalid["status"] == "invalid"
    assert invalid["error"]["kind"] == "input_error"


def test_parsed_show_paginates_posts_and_missing_parse_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    html = b"""<title>two posts</title>
<dt>1 Alice 2024/01/01 00:00:00</dt><dd>one</dd>
<dt>2 Bob 2024/01/01 00:00:01</dt><dd>two</dd>"""
    workspace, fetch_id = _workspace_with_fetch(tmp_path, _THREAD_URL, html)
    assert cli.main(["parse", "--workspace", str(workspace.root), "--fetch-id", str(fetch_id)]) == 0
    parse_id = _json_output(capsys)["parse"]["id"]

    assert (
        cli.main(
            [
                "parsed",
                "show",
                "--workspace",
                str(workspace.root),
                "--parse-id",
                str(parse_id),
                "--limit",
                "1",
                "--offset",
                "1",
            ]
        )
        == 0
    )
    page = _json_output(capsys)["page"]
    assert [post["original_number"] for post in page["posts"]] == [2]

    assert (
        cli.main(["parsed", "show", "--workspace", str(workspace.root), "--parse-id", "999"]) == 1
    )
    missing = _json_output(capsys)
    assert missing["status"] == "not_found"
