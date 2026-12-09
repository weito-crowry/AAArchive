from pathlib import Path

from aaarchive.links import decode_html_detailed
from aaarchive.parsing.models import AdapterContext, ParsePage
from aaarchive.parsing.registry import default_adapter_registry

_FIXTURES = Path(__file__).parent / "fixtures"
_ENTRY1_URL = (
    "https://web.archive.org/web/20120806204554id_/"
    "http://yaruyarablog.com:80/nagaregaiden_entry1.html"
)
_ENTRY29_URL = (
    "https://web.archive.org/web/20160408061523id_/"
    "http://yaruyarablog.com/nagaregaiden_entry29.html"
)


def _parse(fixture_name: str, url: str) -> ParsePage:
    selection = default_adapter_registry().select(url)
    assert selection.adapter is not None
    return selection.adapter.parse(_context(fixture_name, url), selection.page_kind)


def _context(fixture_name: str, url: str) -> AdapterContext:
    decoded = decode_html_detailed((_FIXTURES / fixture_name).read_bytes())
    return AdapterContext(url, url, decoded.text, decoded.encoding, decoded.source)


def test_registry_accepts_only_exact_yaruyarablog_wayback_article_urls() -> None:
    registry = default_adapter_registry()
    accepted = (
        "https://web.archive.org/web/20120806204554/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        _ENTRY1_URL,
    )
    rejected = (
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org.evil/web/20120806204554/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20120806204554/"
        "http://yaruyarablog.com.evil/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20120806204554/"
        "http://yaruyarablog.com:8080/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20120806204554im_/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org/web/2012080620455/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20121332259999/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20120806204554/http://yaruyarablog.com/category/entry1.html",
        "https://web.archive.org/web/20120806204554/"
        "https://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org:8443/web/20120806204554/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20120806204554/"
        "http://user@yaruyarablog.com/nagaregaiden_entry1.html",
        "https://web.archive.org/web/20120806204554/"
        "http://yaruyarablog.com/nagaregaiden_entry1.html?preview=1",
    )

    for url in accepted:
        selection = registry.select(url)
        assert selection.adapter is not None
        assert selection.adapter.adapter_id == "wordpress_yaruyarablog"
        assert selection.page_kind == "aggregator_article"

    for url in rejected:
        assert registry.select(url).adapter is None


def test_entry1_extracts_listed_posts_and_preserves_aa_whitespace() -> None:
    page = _parse("wordpress_yaruyarablog_entry1.html", _ENTRY1_URL)

    assert page.page_kind == "aggregator_article"
    assert page.status == "succeeded"
    assert page.title == "やる夫は流れついたようです 外伝 第1話"
    assert page.article is not None
    assert page.article.site_key == "wordpress:yaruyarablog.com"
    assert page.article.article_key == "nagaregaiden_entry1"
    assert page.article.canonical_url == "http://yaruyarablog.com/nagaregaiden_entry1.html"
    assert page.article.published_at_raw == "2012-07-28"
    assert [post.ordinal for post in page.posts] == [1, 2, 3]
    assert [post.original_number for post in page.posts] == [2, 54, 53]
    assert page.posts[0].datetime_raw == "2012/07/28(土) 02:46:09"
    assert page.posts[0].trip == "◆TRIP"
    assert page.posts[0].uid == "ABC123"
    assert page.posts[0].body == "　┌──┐\u00a0\n　│ AA │\n　└──┘\n次の行　"
    assert page.posts[1].datetime_raw == "2012/07/28(土) 03:18:34"
    assert page.posts[1].body == "作者補足"
    assert page.posts[2].datetime_raw == "2012/07/28(土) 03:15:20"
    assert page.posts[2].body == "本編側の本文\n"
    assert not any(post.original_number in {901, 902, 903} for post in page.posts)


def test_entry29_layout_excludes_embedded_navigation_and_comment_content() -> None:
    page = _parse("wordpress_yaruyarablog_entry29.html", _ENTRY29_URL)

    assert page.status == "succeeded"
    assert page.title == "やる夫は流れついたようです 外伝 第29話"
    assert page.article is not None
    assert page.article.article_key == "nagaregaiden_entry29"
    assert page.article.canonical_url == ("http://yaruyarablog.com/nagaregaiden_entry29.html")
    assert page.article.published_at_raw == "2012-11-23"
    assert [post.ordinal for post in page.posts] == [1, 2]
    assert [post.original_number for post in page.posts] == [759, 794]
    assert page.posts[0].datetime_raw == "2012/11/13(火) 20:56:20"
    assert page.posts[0].body == "　　本文　\u00a0一行目\n　　二行目"
    assert page.posts[1].body == "末尾の本文 "
    assert not any(post.original_number in {900, 901} for post in page.posts)


def test_legacy_single_body_layout_extracts_posts_without_navigation_or_comments() -> None:
    page = _parse(
        "wordpress_yaruyarablog_single_body.html",
        "https://web.archive.org/web/20121117090152id_/"
        "http://yaruyarablog.com/nagaregaiden_entry5.html",
    )

    assert page.status == "succeeded"
    assert page.title == "やる夫は流れついたようです 外伝 第5話"
    assert page.article is not None
    assert page.article.published_at_raw == "2012-07-29"
    assert [post.original_number for post in page.posts] == [232, 233]
    assert page.posts[0].body == "　┌──┐\n　│ AA │\n　└──┘"
    assert page.posts[1].body == "二行の本文"
    assert not any(post.original_number in {901, 902, 903} for post in page.posts)
