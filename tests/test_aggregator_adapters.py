from aaarchive.links import decode_html_detailed
from aaarchive.parsing.adapters.fc2 import FC2ArticleAdapter
from aaarchive.parsing.adapters.r401 import R401IndexAdapter
from aaarchive.parsing.models import AdapterContext


def _context(url: str, html: str) -> AdapterContext:
    decoded = decode_html_detailed(html.encode("utf-8"))
    return AdapterContext(url, url, decoded.text, decoded.encoding, decoded.source)


def test_r401_index_keeps_display_order_duplicates_and_article_hosts() -> None:
    url = "https://rss.r401.net/yaruo/categories/15204"
    html = "".join(
        (
            "<!doctype html><html><head><title>Fixture index</title></head><body>",
            '<div class="item item-cat s">category heading</div>',
            '<div class="item item-grid-21"><div class="item-name s">',
            '<a href="http://yarucha.blog.fc2.com/blog-entry-1015.html">',
            "魔道砲兵 サブカルなのは EC 01</a></div>",
            '<div class="item-date">2026/12/01</div></div>',
            '<div class="item item-grid-21"><div class="item-name s">',
            '<a href="https://yarucha.blog.fc2.com/blog-entry-1015.html">',
            "魔道砲兵 EC 01 再掲</a></div></div>",
            '<div class="item item-grid-21"><div class="item-name s">',
            '<a href="https://mirror.example/story/2">別ホストの記事 その2</a>',
            "</div></div>",
            '<a href="https://outside.example/not-an-entry">outside navigation</a>',
            "</body></html>",
        )
    )

    page = R401IndexAdapter().parse(_context(url, html), "aggregator_index")

    assert page.status == "succeeded"
    assert page.diagnostics == ()
    assert [entry.ordinal for entry in page.index_entries] == [1, 2, 3]
    assert [entry.title for entry in page.index_entries] == [
        "魔道砲兵 サブカルなのは EC 01",
        "魔道砲兵 EC 01 再掲",
        "別ホストの記事 その2",
    ]
    assert page.index_entries[0].episode_hint == "EC 01"
    assert page.index_entries[0].published_at_raw == "2026/12/01"
    assert page.index_entries[0].article_url.startswith("http://yarucha.blog.fc2.com/")
    assert page.index_entries[1].article_url != page.index_entries[0].article_url
    assert page.index_entries[2].article_url == "https://mirror.example/story/2"


def test_fc2_article_extracts_listed_posts_and_preserves_body_and_references() -> None:
    url = "https://yarucha.blog.fc2.com/blog-entry-1015.html"
    html = "".join(
        (
            "<!doctype html><html><head>",
            '<meta property="og:title" content="Fixture story EC 01">',
            '<meta property="og:url" content="https://yarucha.blog.fc2.com/blog-entry-1015.html">',
            '<meta property="article:published_time" content="2026-12-01T12:00:00+09:00">',
            '</head><body><div id="main_body"><span class="aa"><font>',
            '<dt><a name="40"></a>40 ：普通の名無しさん <span class="mail">&lt;sage&gt;</span>',
            ' ： <span class="time">2025/01/02(木) 12:13:14 ID:xyz123</span></dt>',
            "<dd> 　AA&nbsp;&amp; line<br>　　　　next ",
            '<a href="https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1405436444/40">',
            "&gt;&gt;40</a></dd>",
            "<dt>番号なし ：投稿者不明</dt><dd>本文のみ</dd>",
            "</font></span></div></body></html>",
        )
    )

    page = FC2ArticleAdapter().parse(_context(url, html), "aggregator_article")

    assert page.status == "succeeded"
    assert page.article is not None
    assert page.article.site_key == "fc2:yarucha.blog.fc2.com"
    assert page.article.article_key == "1015"
    assert page.article.title == "Fixture story EC 01"
    assert page.article.published_at_raw == "2026-12-01T12:00:00+09:00"
    assert page.article.original_thread_url is None
    assert [post.original_number for post in page.posts] == [40, None]
    assert page.posts[0].name == "普通の名無しさん"
    assert page.posts[0].email == "sage"
    assert page.posts[0].uid == "xyz123"
    assert page.posts[0].body == " 　AA\u00a0& line\n　　　　next >>40"
    assert page.posts[0].references[0].kind == "quote"
    assert page.posts[0].references[0].target_thread_key == "1405436444"
    assert page.posts[0].references[0].target_number == 40


def test_r401_and_fc2_adapters_recognize_separate_host_roles() -> None:
    index = R401IndexAdapter()
    article = FC2ArticleAdapter()

    assert index.recognizes("https://rss.r401.net/yaruo/categories/15204")
    assert not index.recognizes("https://yarucha.blog.fc2.com/blog-entry-1015.html")
    assert article.recognizes("https://yarucha.blog.fc2.com/blog-entry-1015.html")
    assert not article.recognizes("https://rss.r401.net/yaruo/categories/15204")


def test_fc2_article_without_recognized_post_boundaries_is_failed() -> None:
    url = "https://yarucha.blog.fc2.com/blog-entry-1015.html"

    page = FC2ArticleAdapter().parse(
        _context(
            url, "<html><head><title>Fixture</title></head><body>not a post page</body></html>"
        ),
        "aggregator_article",
    )

    assert page.status == "failed"
    assert page.posts == ()
    assert any(item.code == "listed_post_boundaries_not_found" for item in page.diagnostics)
