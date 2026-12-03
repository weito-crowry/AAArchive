from pathlib import Path

from aaarchive.parsing.models import AdapterContext
from aaarchive.parsing.registry import default_adapter_registry

_FIXTURES = Path(__file__).parent / "fixtures"
_ARTICLE_URL = "https://yaruobook.jp/?p=900001&utm_source=fixture"
_CATEGORY_URL = "https://yaruobook.jp/?cat=900"


def _context(url: str, fixture_name: str) -> AdapterContext:
    html = (_FIXTURES / fixture_name).read_text(encoding="utf-8")
    return AdapterContext(url, url, html, "utf-8", "fixture")


def test_yaruobook_article_extracts_observed_posts_and_curated_links() -> None:
    selection = default_adapter_registry().select(_ARTICLE_URL)

    assert selection.adapter is not None
    assert selection.adapter.adapter_id == "yaruobook"
    assert selection.page_kind == "aggregator_article"
    page = selection.adapter.parse(
        _context(_ARTICLE_URL, "yaruobook_article.html"), selection.page_kind
    )

    assert page.status == "partial"
    assert page.title == "架空の作品記事　第一話"
    assert page.article is not None
    assert page.article.site_key == "yaruobook:yaruobook.jp"
    assert page.article.article_key == "900001"
    assert page.article.canonical_url == "https://yaruobook.jp/?p=900001"
    assert page.article.original_thread_url == (
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/20300102030405/"
    )
    assert [post.original_number for post in page.posts] == [711, 713]
    first, missing = page.posts
    assert first.name == "名無し"
    assert first.trip == "◆FAKE-TRIP"
    assert first.datetime_raw == "2030/01/02(火) 03:04:05"
    assert first.datetime_iso is None
    assert first.uid == "FakeUid"
    assert first.body == " 　AA\u00a0line\n　次の行\t末尾 "
    assert missing.trip == "◆OTHER-TRIP"
    assert missing.body_missing is True
    assert any(item.code == "listed_post_body_missing" for item in page.diagnostics)
    assert all(post.original_number not in {888, 999} for post in page.posts)

    links = {(item.purpose, item.url) for item in page.source_links}
    assert ("category_index_candidate", "https://yaruobook.jp/?cat=900") in links
    assert ("next_episode_candidate", "https://yaruobook.jp/?p=900002") in links
    assert ("previous_episode_candidate", "https://yaruobook.jp/?p=900002") not in links
    assert (
        sum(
            item.purpose == "next_episode_candidate"
            and item.url == "https://yaruobook.jp/?p=900002"
            for item in page.source_links
        )
        == 2
    )
    assert ("thread_candidate", page.article.original_thread_url) in links
    assert not any("ads.example.invalid" in item.url for item in page.source_links)


def test_yaruobook_category_index_preserves_card_order_and_excludes_sidebar() -> None:
    selection = default_adapter_registry().select(_CATEGORY_URL)

    assert selection.adapter is not None
    assert selection.adapter.adapter_id == "yaruobook"
    assert selection.page_kind == "aggregator_index"
    page = selection.adapter.parse(
        _context(_CATEGORY_URL, "yaruobook_category.html"), selection.page_kind
    )

    assert page.status == "succeeded"
    assert page.title == "架空作品一覧"
    assert [entry.article_url for entry in page.index_entries] == [
        "https://yaruobook.jp/?p=900001",
        "https://yaruobook.jp/?p=900002",
    ]
    assert [entry.title for entry in page.index_entries] == [
        "架空の作品記事　第一話",
        "架空の作品記事　第二話",
    ]
    assert "架空の作品記事　第一話" in page.index_entries[0].display_text
    assert "2030年1月3日" in page.index_entries[0].display_text
    assert "架空の作品記事　第二話" in page.index_entries[1].display_text
    assert "2030年1月4日" in page.index_entries[1].display_text
    assert [entry.published_at_raw for entry in page.index_entries] == [
        "2030年1月3日",
        "2030年1月4日",
    ]


def test_yaruobook_url_roles_are_limited_to_wordpress_post_and_category_queries() -> None:
    registry = default_adapter_registry()

    article = registry.select("https://yaruobook.jp/?p=900001#comments")
    category = registry.select(_CATEGORY_URL)
    unsupported = registry.select("https://example.invalid/?p=900001")

    assert article.adapter is not None and article.page_kind == "aggregator_article"
    assert category.adapter is not None and category.page_kind == "aggregator_index"
    assert unsupported.adapter is None
