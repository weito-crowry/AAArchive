import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from aaarchive import cli
from aaarchive.acquisition import AcquisitionService
from aaarchive.workspace import Workspace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"


def run_cli(*arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(SOURCE_ROOT), environment.get("PYTHONPATH", "")) if value
    )
    return subprocess.run(
        [sys.executable, "-m", "aaarchive", *arguments],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        check=False,
        encoding="utf-8",
        text=True,
    )


@pytest.mark.unit
def test_help_shows_cli_usage_and_version_option() -> None:
    result = run_cli("--help")

    assert result.returncode == 0, result.stderr
    assert "usage: aaarchive" in result.stdout
    assert "--version" in result.stdout


def test_curation_create_help_reports_shared_article_order_limit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["curation", "--help"])

    assert raised.value.code == 0
    assert "1000" in capsys.readouterr().out


@pytest.mark.unit
def test_version_prints_package_version() -> None:
    result = run_cli("--version")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "aaarchive 0.1.0"


@pytest.mark.integration
def test_cli_workspace_source_local_import_and_links_emit_json(tmp_path: Path) -> None:
    workspace = tmp_path / "作品 workspace"
    page = tmp_path / "目次.html"
    page.write_text('<a href="/story">第一話</a>', encoding="utf-8")

    initialized = run_cli("project", "init", "--workspace", str(workspace), "--name", "作品")
    assert initialized.returncode == 0, initialized.stderr
    project_result = json.loads(initialized.stdout)
    assert project_result["status"] == "succeeded"
    assert project_result["project"]["name"] == "作品"

    seeded = run_cli(
        "source",
        "add",
        "--workspace",
        str(workspace),
        "https://example.test/index#toc",
        "--kind",
        "aggregator_index",
    )
    assert seeded.returncode == 0, seeded.stderr
    assert json.loads(seeded.stdout)["source"]["url"] == "https://example.test/index"

    imported = run_cli(
        "acquire",
        "--workspace",
        str(workspace),
        "--file",
        str(page),
        "--source-url",
        "https://example.test/index",
    )
    assert imported.returncode == 0, imported.stderr
    fetch_result = json.loads(imported.stdout)
    fetch_id = fetch_result["fetch_id"]
    assert fetch_result["sha256"]

    listed = run_cli("links", "--workspace", str(workspace), "--fetch-id", str(fetch_id))
    assert listed.returncode == 0, listed.stderr
    links_result = json.loads(listed.stdout)
    assert links_result["links"][0]["url"] == "https://example.test/story"
    assert links_result["links"][0]["text"] == "第一話"

    status = run_cli("project", "status", "--workspace", str(workspace))
    assert status.returncode == 0, status.stderr
    status_result = json.loads(status.stdout)
    assert status_result["status"] == "succeeded"
    assert status_result["workspace"]["successful_fetches"] == 1
    assert status.stderr == ""


@pytest.mark.integration
def test_cli_rejects_multiple_acquisition_sources_with_exit_code_two(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "archive"
    initialized = run_cli("project", "init", "--workspace", str(workspace), "--name", "作品")
    assert initialized.returncode == 0

    result = run_cli(
        "acquire",
        "--workspace",
        str(workspace),
        "https://example.test/page",
        "--file",
        str(tmp_path / "page.html"),
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr


@pytest.mark.integration
def test_cli_reports_invalid_url_as_json_without_starting_a_request(tmp_path: Path) -> None:
    workspace = tmp_path / "archive"
    initialized = run_cli("project", "init", "--workspace", str(workspace), "--name", "作品")
    assert initialized.returncode == 0

    result = run_cli(
        "acquire",
        "--workspace",
        str(workspace),
        "https://invalid host.example/path",
    )

    assert result.returncode == 2
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["status"] == "invalid"
    assert payload["error"]["kind"] == "input_error"


@pytest.mark.integration
def test_cli_link_batch_reports_partial_failure_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "index.html"
    source.write_text(
        '<a href="/missing">missing</a><a href="/available">available</a>',
        encoding="utf-8",
    )
    seed = AcquisitionService(workspace).import_file(
        source, source_url="https://example.test/index"
    )
    assert seed.fetch_id is not None
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        status_code = 404 if request.url.path == "/missing" else 200
        return httpx.Response(status_code, content=b"body", request=request)

    def service_factory(selected_workspace: Workspace) -> AcquisitionService:
        return AcquisitionService(
            selected_workspace,
            transport=httpx.MockTransport(handler),
            max_attempts=1,
            monotonic=lambda: 0.0,
            sleep=lambda _: None,
        )

    monkeypatch.setattr(cli, "create_acquisition_service", service_factory)
    exit_code = cli.main(
        ["acquire", "--workspace", str(workspace.root), "--links-from", str(seed.fetch_id)]
    )

    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert exit_code == 1
    assert captured.err == ""
    assert result["status"] == "partial"
    assert result["successful_count"] == 1
    assert result["failed_count"] == 1
    assert requested == ["/missing", "/available"]
