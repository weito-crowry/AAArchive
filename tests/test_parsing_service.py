from pathlib import Path

import pytest

from aaarchive.database import connect_database
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.models import FetchRecord
from aaarchive.parsing.adapters.fc2 import FC2ArticleAdapter
from aaarchive.parsing.adapters.r401 import R401IndexAdapter
from aaarchive.parsing.models import ParseRecord
from aaarchive.parsing.registry import AdapterRegistry, default_adapter_registry
from aaarchive.parsing.repository import ParseRepository
from aaarchive.parsing.service import ParseService
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_URL = "https://rss.r401.net/yaruo/categories/15204"
_HTML = b"""<html><title>Fixture</title><div class="item">
<div class="item-name"><a href="https://yarucha.blog.fc2.com/blog-entry-1.html">EC 01</a></div>
</div></html>"""


def _workspace_with_fetch(
    tmp_path: Path, url: str = _URL, content: bytes = _HTML
) -> tuple[Workspace, FetchRecord]:
    workspace = Workspace.init(tmp_path / "workspace", "解析試験")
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
    return workspace, fetch


def test_default_registry_keeps_index_and_article_hosts_separate() -> None:
    registry = default_adapter_registry()

    adapters = {adapter.adapter_id: adapter for adapter in registry.list_adapters()}

    assert set(adapters) == {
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
    assert adapters["r401"].page_kinds == ("aggregator_index",)
    assert adapters["shaberup_wizdom"].page_kinds == ("thread",)
    assert adapters["fc2_yarucha"].page_kinds == ("aggregator_article",)
    assert adapters["fc2_yaruyarablog"].page_kinds == ("aggregator_article",)
    assert adapters["fc2_yaruonichijou"].page_kinds == ("aggregator_article",)
    assert adapters["wordpress_yaruyarablog"].page_kinds == ("aggregator_article",)
    assert adapters["yaruobook"].page_kinds == ("aggregator_index", "aggregator_article")
    assert adapters["yarufox"].page_kinds == ("thread",)
    assert isinstance(registry.by_id("fc2_yarucha"), FC2ArticleAdapter)
    assert isinstance(registry.by_id("r401"), R401IndexAdapter)


def test_same_input_reuses_parse_and_refresh_keeps_a_new_revision(tmp_path: Path) -> None:
    workspace, fetch = _workspace_with_fetch(tmp_path)
    adapter = R401IndexAdapter()
    service = ParseService(workspace, AdapterRegistry((adapter,)))

    first = service.parse_fetch(fetch.id)
    reused = service.parse_fetch(fetch.id)
    adapter.revision = "4"
    revised = service.parse_fetch(fetch.id)
    refreshed = service.parse_fetch(fetch.id, refresh=True)

    assert first.record.id == reused.record.id
    assert reused.reused is True
    assert revised.record.id != first.record.id
    assert revised.record.adapter_revision == "4"
    assert refreshed.record.id != revised.record.id
    assert refreshed.record.input_fingerprint == revised.record.input_fingerprint
    with connect_database(workspace.db_path) as connection:
        rows = connection.execute("SELECT id, status FROM parse_records ORDER BY id").fetchall()
        assert len(rows) == 3
        assert connection.execute("SELECT COUNT(*) FROM aggregate_index_entries").fetchone()[0] == 3


def test_same_bytes_from_different_urls_have_distinct_parse_fingerprints(
    tmp_path: Path,
) -> None:
    workspace, first_fetch = _workspace_with_fetch(tmp_path)
    second_url = "https://rss.r401.net/yaruo/categories/15204?view=2"
    artifact = RawStore(workspace.root).store(_HTML)
    second_fetch = workspace.record_fetch(
        source_kind="http",
        requested_url=second_url,
        final_url=second_url,
        import_name=None,
        started_at="2026-12-02T00:01:00+00:00",
        finished_at="2026-12-02T00:01:01+00:00",
        status="succeeded",
        artifact=artifact,
        content_type="text/html; charset=utf-8",
        charset_hint="utf-8",
    )
    service = ParseService(workspace)

    first = service.parse_fetch(first_fetch.id)
    second = service.parse_fetch(second_fetch.id)

    assert first.record.artifact_sha256 == second.record.artifact_sha256
    assert first.record.input_fingerprint != second.record.input_fingerprint
    assert first.record.id != second.record.id


def test_failed_partial_and_unknown_inputs_are_not_silently_reused(tmp_path: Path) -> None:
    workspace, fetch = _workspace_with_fetch(tmp_path, content=b"<html><title>Empty</title></html>")
    service = ParseService(workspace)

    first = service.parse_fetch(fetch.id)
    second = service.parse_fetch(fetch.id)

    assert first.record.status == "failed"
    assert second.record.id != first.record.id
    assert second.reused is False
    with pytest.raises(InputValidationError):
        service.parse_fetch(fetch.id, adapter_id="unknown-adapter")


def test_failed_fetch_cannot_be_parsed_as_a_successful_empty_page(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "解析失敗")
    fetch = workspace.record_fetch(
        source_kind="http",
        requested_url=_URL,
        final_url=None,
        import_name=None,
        started_at="2026-12-02T00:00:00+00:00",
        finished_at="2026-12-02T00:00:01+00:00",
        status="failed",
        error_kind="http_error",
    )

    with pytest.raises(WorkspaceError):
        ParseService(workspace).parse_fetch(fetch.id)


def test_repository_returns_typed_page_and_allows_body_opt_in(tmp_path: Path) -> None:
    workspace, fetch = _workspace_with_fetch(tmp_path)
    service = ParseService(workspace)
    result = service.parse_fetch(fetch.id)
    repository = ParseRepository(workspace)

    summary = repository.get_parse(result.record.id)
    bodyless = repository.get_page(result.record.id)
    full = repository.get_page(result.record.id, include_body=True)

    assert isinstance(summary, ParseRecord)
    assert summary == result.record
    assert bodyless is not None and bodyless.index_entries[0].title == "EC 01"
    assert full is not None and full.page_kind == "aggregator_index"


def test_fc2_parse_persists_present_empty_and_missing_body_states(tmp_path: Path) -> None:
    url = "https://yarucha.blog.fc2.com/blog-entry-123.html"
    html = b"""<html><title>Fixture</title><div class="aa">
<dt>1 Name: Writer 2012/03/04 10:20:30 ID:first</dt><dd>body</dd>
<dt>2 Name: Writer 2012/03/04 10:21:30 ID:second</dt><dd></dd>
<dt>3 Name: Writer 2012/03/04 10:22:30 ID:third</dt>
</div></html>"""
    workspace, fetch = _workspace_with_fetch(tmp_path, url, html)

    result = ParseService(workspace).parse_fetch(fetch.id)

    assert result.record.status == "partial"
    with connect_database(workspace.db_path) as connection:
        states = [
            str(row[0])
            for row in connection.execute(
                "SELECT body_state FROM listed_posts WHERE parse_id = ? ORDER BY ordinal",
                (result.record.id,),
            )
        ]
    assert states == ["present", "empty", "missing"]


def test_yaruobook_parse_flows_through_default_registry_and_repository(tmp_path: Path) -> None:
    article_url = "https://yaruobook.jp/?p=900001"
    html = (Path(__file__).parent / "fixtures" / "yaruobook_article.html").read_bytes()
    workspace, fetch = _workspace_with_fetch(tmp_path, article_url, html)

    result = ParseService(workspace).parse_fetch(fetch.id)
    page = ParseRepository(workspace).get_page(result.record.id, include_body=True)

    assert result.record.adapter_id == "yaruobook"
    assert result.record.page_kind == "aggregator_article"
    assert result.record.status == "partial"
    assert page is not None and page.article is not None
    assert page.article.article_key == "900001"
    assert [post.original_number for post in page.posts] == [711, 713]
    assert page.posts[0].body == " 　AA\u00a0line\n　次の行\t末尾 "
    assert any(link.purpose == "category_index_candidate" for link in page.source_links)


def test_yaruyarablog_parse_flows_through_default_registry_and_repository(tmp_path: Path) -> None:
    article_url = "http://yaruyarablog.blog.fc2.com/blog-entry-1.html"
    html = (Path(__file__).parent / "fixtures" / "fc2_yaruyarablog_article.html").read_bytes()
    workspace, fetch = _workspace_with_fetch(tmp_path, article_url, html)

    result = ParseService(workspace).parse_fetch(fetch.id)
    page = ParseRepository(workspace).get_page(result.record.id, include_body=True)

    assert result.record.adapter_id == "fc2_yaruyarablog"
    assert result.record.page_kind == "aggregator_article"
    assert result.record.status == "succeeded"
    assert result.record.record_count == 2
    assert page is not None and page.article is not None
    assert page.article.title == "やる夫は流れついたようです 第1話"
    assert [post.original_number for post in page.posts] == [1, 7]


def test_saved_wayback_fetch_reparses_after_an_unsupported_result(tmp_path: Path) -> None:
    url = (
        "https://web.archive.org/web/20120806204554id_/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html"
    )
    fixture = Path(__file__).parent / "fixtures" / "wordpress_yaruyarablog_entry1.html"
    content = fixture.read_bytes()
    workspace, fetch = _workspace_with_fetch(tmp_path, url, content)

    unsupported = ParseService(workspace, AdapterRegistry(())).parse_fetch(fetch.id)
    reparsed = ParseService(workspace).parse_fetch(fetch.id)
    page = ParseRepository(workspace).get_page(reparsed.record.id, include_body=True)

    assert unsupported.record.status == "unsupported"
    assert unsupported.record.record_count == 0
    assert reparsed.record.id != unsupported.record.id
    assert reparsed.reused is False
    assert reparsed.record.adapter_id == "wordpress_yaruyarablog"
    assert reparsed.record.status == "succeeded"
    assert reparsed.record.fetch_id == fetch.id
    assert reparsed.record.requested_url == url
    assert reparsed.record.final_url == url
    assert reparsed.record.artifact_sha256 == fetch.artifact_sha256
    saved_fetch = workspace.get_fetch(fetch.id)
    assert saved_fetch is not None
    assert saved_fetch.finished_at == fetch.finished_at
    assert page is not None and page.article is not None
    assert page.article.canonical_url == "http://yaruyarablog.com/nagaregaiden_entry1.html"
    assert page.article.canonical_url != reparsed.record.final_url
