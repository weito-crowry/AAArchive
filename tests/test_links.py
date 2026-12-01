from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from aaarchive.acquisition import AcquisitionService
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.links import LinkFilter, LinkService, apply_link_filters, parse_html_links
from aaarchive.urls import normalize_http_url
from aaarchive.workspace import Workspace


@pytest.mark.unit
def test_html_links_resolve_base_and_keep_occurrences_and_unfetchable_links() -> None:
    html = """<html><head><base href="../stories/"></head><body>
    <a href="chapter.html?x=1&amp;y=2#comments">第一 <b>話</b></a>
    <a href="chapter.html?x=1&amp;y=2">duplicate</a>
    <a href="#section">same page</a>
    <a href="mailto:author@example.test">mail</a>
    <a href="https://outside.test/other">outside</a>
    </body></html>""".encode("utf-8")

    result = parse_html_links(
        html,
        base_url="https://example.test/archive/index.html",
    )

    assert result.base_url == "https://example.test/stories/"
    assert [link.position for link in result.links] == [1, 2, 3, 4, 5]
    assert result.links[0].url == "https://example.test/stories/chapter.html?x=1&y=2"
    assert result.links[0].text == "第一 話"
    assert result.links[1].url == result.links[0].url
    assert result.links[2].url is None
    assert result.links[2].reason == "fragment_only"
    assert result.links[3].url is None
    assert result.links[3].reason == "unsupported_scheme"
    assert result.links[4].url == "https://outside.test/other"


@pytest.mark.unit
def test_local_html_without_base_keeps_relative_links_unresolved() -> None:
    result = parse_html_links(b'<a href="relative/page">relative</a><a href="/root">root</a>')

    assert [link.url for link in result.links] == [None, None]
    assert [link.reason for link in result.links] == [
        "relative_url_without_base",
        "relative_url_without_base",
    ]


@pytest.mark.unit
def test_html_charset_meta_decodes_shift_jis_anchor_text() -> None:
    html = '<meta charset="shift_jis"><a href="/story">作品リンク</a>'.encode("shift_jis")

    result = parse_html_links(html, base_url="https://example.test/index")

    assert result.encoding == "shift_jis"
    assert result.links[0].text == "作品リンク"
    assert result.links[0].url == "https://example.test/story"


@pytest.mark.unit
def test_invalid_charset_hint_is_reported_before_utf8_fallback() -> None:
    result = parse_html_links(
        b'<a href="/story">UTF-8</a>',
        charset_hint="not-a-real-charset",
        base_url="https://example.test/index",
    )

    assert result.encoding == "utf-8"
    assert result.links[0].text == "UTF-8"
    assert "invalid_http_charset" in result.warnings


@pytest.mark.unit
def test_non_text_codec_falls_back_to_valid_japanese_meta_charset() -> None:
    html = '<meta charset="shift_jis"><a href="/story">作品リンク</a>'.encode("shift_jis")

    result = parse_html_links(
        html,
        charset_hint="base64_codec",
        base_url="https://example.test/index",
    )

    assert result.encoding == "shift_jis"
    assert result.links[0].text == "作品リンク"
    assert "http_charset_decode_failed" in result.warnings


@pytest.mark.unit
def test_invalid_meta_charset_falls_back_to_utf8() -> None:
    html = '<meta charset="not-a-real-charset"><a href="/story">日本語</a>'.encode("utf-8")

    result = parse_html_links(html, base_url="https://example.test/index")

    assert result.encoding == "utf-8"
    assert result.links[0].text == "日本語"
    assert "invalid_meta_charset" in result.warnings


@pytest.mark.unit
def test_filters_deduplicate_for_acquisition_and_apply_limit_after_deduplication() -> None:
    html = b"""<a href="/article/1">first</a>
    <a href="/article/1#section">duplicate</a>
    <a href="/article/2">second</a>
    <a href="/article/3">skip this</a>
    <a href="https://outside.test/article/4">external</a>"""
    extraction = parse_html_links(html, base_url="https://example.test/index")
    filters = LinkFilter(
        include_url=(r"/article/",),
        exclude_text=(r"skip",),
        same_host=True,
        limit=1,
    )

    selected = apply_link_filters(
        extraction.links,
        filters,
        base_url=extraction.base_url,
        deduplicate=True,
    )

    assert selected.matching_count == 3
    assert selected.unique_count == 2
    assert selected.duplicate_count == 1
    assert selected.truncated_count == 1
    assert [link.url for link in selected.links] == ["https://example.test/article/1"]


@pytest.mark.unit
def test_display_link_limit_counts_duplicate_occurrences() -> None:
    extraction = parse_html_links(
        b'<a href="/same">one</a><a href="/same#top">two</a><a href="/other">three</a>',
        base_url="https://example.test/index",
    )

    selected = apply_link_filters(
        extraction.links,
        LinkFilter(limit=2),
        base_url=extraction.page_url,
    )

    assert selected.matching_count == 3
    assert selected.unique_count == 2
    assert selected.duplicate_count == 1
    assert selected.truncated_count == 1
    assert len(selected.links) == 2


@pytest.mark.unit
def test_invalid_link_filter_regex_and_hostless_same_host_are_input_errors() -> None:
    with pytest.raises(InputValidationError):
        LinkFilter(include_url=("[",))

    extraction = parse_html_links(b'<a href="https://example.test/a">A</a>')
    with pytest.raises(InputValidationError):
        apply_link_filters(extraction.links, LinkFilter(same_host=True), base_url=None)


@pytest.mark.unit
def test_url_rejects_whitespace_in_host() -> None:
    with pytest.raises(InputValidationError):
        normalize_http_url("https://invalid host.example/path")


@pytest.mark.integration
def test_link_service_reads_saved_artifact_and_rejects_failed_fetch_ids(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "page.html"
    source.write_bytes(b'<a href="/story">story</a>')
    imported = AcquisitionService(workspace).import_file(
        source, source_url="https://example.test/index"
    )
    assert imported.fetch_id is not None
    links = LinkService(workspace).query(imported.fetch_id)

    assert links.base_url == "https://example.test/index"
    assert links.links[0].url == "https://example.test/story"
    with pytest.raises(WorkspaceError):
        LinkService(workspace).query(imported.fetch_id + 10)


@pytest.mark.integration
def test_link_query_exposes_unresolved_candidates_for_local_html(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "local.html"
    source.write_text('<a href="relative/story">relative story</a>', encoding="utf-8")
    imported = AcquisitionService(workspace).import_file(source)
    assert imported.fetch_id is not None

    result = LinkService(workspace).query(imported.fetch_id)

    assert len(result.links) == 1
    assert result.links[0].url is None
    assert result.links[0].reason == "relative_url_without_base"
    assert result.matching_count == 1
    assert result.unique_count == 0


@pytest.mark.integration
def test_link_based_acquisition_deduplicates_and_continues_after_failure(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "index.html"
    source.write_text(
        '<a href="/fail">fail</a><a href="/ok">ok</a><a href="/ok#top">duplicate</a>',
        encoding="utf-8",
    )
    seed = AcquisitionService(workspace).import_file(
        source, source_url="https://example.test/index"
    )
    assert seed.fetch_id is not None
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        status = 404 if request.url.path == "/fail" else 200
        return httpx.Response(status, content=b"body", request=request)

    service = AcquisitionService(
        workspace,
        transport=httpx.MockTransport(handler),
        max_attempts=1,
        sleep=lambda _: None,
        monotonic=lambda: 0.0,
        clock=lambda: datetime(2026, 12, 2, tzinfo=UTC),
    )
    with service:
        result = service.acquire_links_from(seed.fetch_id)

    assert result.status == "partial"
    assert result.matched_count == 3
    assert result.duplicate_count == 1
    assert result.successful_count == 1
    assert result.failed_count == 1
    assert calls == ["/fail", "/ok"]


@pytest.mark.integration
def test_empty_link_batch_is_not_reported_as_success(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "archive", "作品")
    source = tmp_path / "local.html"
    source.write_text('<a href="relative/story">story</a>', encoding="utf-8")
    seed = AcquisitionService(workspace).import_file(source)
    assert seed.fetch_id is not None

    result = AcquisitionService(workspace).acquire_links_from(seed.fetch_id)

    assert result.status == "no_targets"
    assert result.successful_count == 0
    assert result.failed_count == 0
