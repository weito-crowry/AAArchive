from pathlib import Path

from aaarchive.links import decode_html_detailed
from aaarchive.parsing.models import AdapterContext
from aaarchive.parsing.registry import default_adapter_registry

_HOST = "yaruonichijou.com"
_ARTICLE_URL = f"https://{_HOST}/blog-entry-42.html"
_FIXTURES = Path(__file__).parent / "fixtures"


def _context(fixture_name: str, url: str = _ARTICLE_URL) -> AdapterContext:
    decoded = decode_html_detailed((_FIXTURES / fixture_name).read_bytes())
    return AdapterContext(url, url, decoded.text, decoded.encoding, decoded.source)


def test_yaruonichijou_article_preserves_posts_aa_and_source_thread() -> None:
    selection = default_adapter_registry().select(_ARTICLE_URL)

    assert selection.adapter is not None
    assert selection.adapter.adapter_id == "fc2_yaruonichijou"
    page = selection.adapter.parse(_context("fc2_yaruonichijou_article.html"), selection.page_kind)

    assert page.status == "succeeded"
    assert page.title == "Synthetic episode"
    assert page.article is not None
    assert page.article.site_key == "fc2:yaruonichijou.com"
    assert page.article.article_key == "42"
    assert page.article.canonical_url == _ARTICLE_URL
    assert page.article.published_at_raw == "2025-01-02T12:00:00+09:00"
    assert page.article.original_thread_url == (
        "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1405436444/40"
    )
    assert [post.original_number for post in page.posts] == [40, 44]
    assert page.posts[0].name == "匿名A"
    assert page.posts[0].trip == "◆Abc123"
    assert page.posts[0].datetime_raw == "2025/01/02(木) 12:13:14"
    assert page.posts[0].uid == "xyz123"
    assert page.posts[0].body == "\n  ┌──┐\n　AA\u00a0 text\ntail　>>40"
    assert page.posts[0].references[0].kind == "quote"
    assert page.posts[0].references[0].target_number == 40
    assert page.posts[1].body == "\n本文 末尾　"
    assert not any(post.original_number in {999, 998} for post in page.posts)
    assert [(link.purpose, link.url) for link in page.source_links] == [
        (
            "thread_candidate",
            "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1405436444/40",
        )
    ]


def test_yaruonichijou_table_of_contents_keeps_only_article_body_links() -> None:
    url = f"https://{_HOST}/blog-entry-27649.html"
    selection = default_adapter_registry().select(url)

    assert selection.adapter is not None
    page = selection.adapter.parse(_context("fc2_yaruonichijou_toc.html", url), selection.page_kind)

    assert page.status == "partial"
    assert page.article is not None
    assert page.article.article_key == "27649"
    assert page.article.canonical_url == url
    assert page.posts == ()
    assert [(link.purpose, link.url, link.display_text) for link in page.source_links] == [
        ("related_episode_candidate", f"https://{_HOST}/blog-entry-10.html", "＃１ 最初の話"),
        ("related_episode_candidate", f"https://{_HOST}/blog-entry-11.html", "＃２ 次の話"),
    ]
    assert any(
        item.code == "listed_post_boundaries_not_found" and item.severity == "warning"
        for item in page.diagnostics
    )


def test_yaruonichijou_article_without_text_body_reports_unavailable() -> None:
    url = f"https://{_HOST}/blog-entry-42.html"
    context = AdapterContext(
        url,
        url,
        '<html><head><meta property="og:title" content="Title"></head><body></body></html>',
        "utf-8",
        "test",
    )
    selection = default_adapter_registry().select(url)

    assert selection.adapter is not None
    page = selection.adapter.parse(context, selection.page_kind)

    assert page.status == "failed"
    assert page.article is not None
    assert page.posts == ()
    assert any(item.code == "article_body_unavailable" for item in page.diagnostics)


def test_yaruonichijou_article_with_missing_post_body_is_partial() -> None:
    url = f"https://{_HOST}/blog-entry-42.html"
    html = """<html><body><div class="ently_outline">
      <div class="ently_title">No body</div><div class="ently_text">
        <span class="aa"><br />9 名前：匿名 投稿日：2025/01/02(木) 12:00:00 ID:abc123</span>
      </div></div></body></html>"""
    context = AdapterContext(url, url, html, "utf-8", "test")
    selection = default_adapter_registry().select(url)

    assert selection.adapter is not None
    page = selection.adapter.parse(context, selection.page_kind)

    assert page.status == "partial"
    assert len(page.posts) == 1
    assert page.posts[0].original_number == 9
    assert page.posts[0].body_missing
    assert any(item.code == "listed_post_body_missing" for item in page.diagnostics)


def test_yaruonichijou_article_parses_narrator_header_and_ignores_aa_decoration() -> None:
    url = f"https://{_HOST}/blog-entry-27648.html"
    html = (
        '<html><body><div class="ently_outline">'
        '<div class="ently_title">Synthetic story</div><div class="ently_text">'
        '<span class="aa"><br />4210 ： 語り人 ◆Trip42 ： '
        "2018/12/09(日) 16:25:22.99 ID:abc123<br /><br />　AA本文<br />  続き</span>"
        '<span class="aa"><br />装飾用AAで投稿headerはない</span>'
        "</div></div></body></html>"
    )
    context = AdapterContext(url, url, html, "utf-8", "test")
    selection = default_adapter_registry().select(url)

    assert selection.adapter is not None
    page = selection.adapter.parse(context, selection.page_kind)

    assert page.status == "succeeded"
    assert [post.original_number for post in page.posts] == [4210]
    assert page.posts[0].name == "語り人"
    assert page.posts[0].trip == "◆Trip42"
    assert page.posts[0].datetime_raw == "2018/12/09(日) 16:25:22.99"
    assert page.posts[0].uid == "abc123"
    assert page.posts[0].body == "\n　AA本文\n  続き"


def test_yaruonichijou_recognizes_only_exact_host_article_urls() -> None:
    registry = default_adapter_registry()
    selection = registry.select(_ARTICLE_URL)

    assert selection.adapter is not None
    assert selection.adapter.adapter_id == "fc2_yaruonichijou"
    adapter = selection.adapter
    assert adapter.recognizes(f"http://{_HOST}/blog-entry-1.html")
    assert not adapter.recognizes("https://other.example/blog-entry-1.html")
    assert not adapter.recognizes(f"https://sub.{_HOST}/blog-entry-1.html")
    assert not adapter.recognizes(f"https://{_HOST}.evil.example/blog-entry-1.html")
    assert not adapter.recognizes(f"ftp://{_HOST}/blog-entry-1.html")
    assert not adapter.recognizes(f"https://{_HOST}/blog-category-1.html")
    assert not adapter.recognizes(f"https://{_HOST}/archives.html")
