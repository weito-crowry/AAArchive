from pathlib import Path

from aaarchive.links import decode_html_detailed
from aaarchive.parsing.models import AdapterContext
from aaarchive.parsing.registry import default_adapter_registry

_URL = "http://yaruyarablog.blog.fc2.com/blog-entry-1.html"
_FIXTURE = Path(__file__).parent / "fixtures" / "fc2_yaruyarablog_article.html"


def _context(url: str = _URL) -> AdapterContext:
    decoded = decode_html_detailed(_FIXTURE.read_bytes())
    return AdapterContext(url, url, decoded.text, decoded.encoding, decoded.source)


def test_yaruyarablog_article_preserves_posts_and_filters_nonarticle_content() -> None:
    selection = default_adapter_registry().select(_URL)

    assert selection.adapter is not None
    assert selection.adapter.adapter_id == "fc2_yaruyarablog"
    page = selection.adapter.parse(_context(), selection.page_kind)

    assert page.page_kind == "aggregator_article"
    assert page.status == "succeeded"
    assert page.title == "やる夫は流れついたようです 第1話"
    assert page.article is not None
    assert page.article.site_key == "fc2:yaruyarablog.blog.fc2.com"
    assert page.article.article_key == "1"
    assert page.article.canonical_url == _URL
    assert page.article.title == page.title
    assert page.article.original_thread_url is None
    assert [post.ordinal for post in page.posts] == [1, 2]
    assert [post.original_number for post in page.posts] == [1, 7]
    assert page.posts[0].name == "michi"
    assert page.posts[0].trip == "◆kg6sb/Aqw6"
    assert page.posts[0].datetime_raw == "2011/11/09(水) 00:04:23"
    assert page.posts[0].uid == "CauoKgzs"
    assert page.posts[0].body == "\n┌─────┐\n│AA\u00a0 body │\n└─────┘\n　"
    assert page.posts[1].body == "\n　本文\u00a0>>1\t末尾 "
    assert page.posts[1].references[0].kind == "quote"
    assert page.posts[1].references[0].target_number == 1
    assert not any(post.original_number in {3, 999} for post in page.posts)

    links = {(link.purpose, link.url) for link in page.source_links}
    assert links == {
        ("related_episode_candidate", "http://yaruyarablog.blog.fc2.com/blog-entry-413.html"),
        ("related_episode_candidate", "http://yaruyarablog.blog.fc2.com/blog-entry-2.html"),
        ("category_index_candidate", "http://yaruyarablog.blog.fc2.com/blog-category-14.html"),
    }
    assert not any(link.purpose == "thread_candidate" for link in page.source_links)


def test_yaruyarablog_adapter_is_limited_to_article_urls_on_exact_host() -> None:
    registry = default_adapter_registry()
    selection = registry.select(_URL)

    assert selection.adapter is not None
    adapter = selection.adapter
    assert adapter.page_kind_for_url(_URL) == "aggregator_article"
    assert not adapter.recognizes("https://other.fc2.com/blog-entry-1.html")
    assert not adapter.recognizes("https://yaruyarablog.blog.fc2.com/blog-category-14.html")
    assert (
        registry.select("https://yaruyarablog.blog.fc2.com/blog-category-14.html").adapter is None
    )
