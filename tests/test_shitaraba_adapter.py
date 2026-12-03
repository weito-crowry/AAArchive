from bs4 import Tag

from aaarchive.links import decode_html_detailed
from aaarchive.parsing.adapters.shitaraba import (
    ShitarabaAdapter,
    board_identity_from_url,
    thread_identity_from_url,
)
from aaarchive.parsing.html import parse_document, text_content
from aaarchive.parsing.models import AdapterContext
from aaarchive.parsing.post import is_deleted

_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1405436444/"


def _context(url: str, html: str) -> AdapterContext:
    decoded = decode_html_detailed(html.encode("utf-8"))
    return AdapterContext(url, url, decoded.text, decoded.encoding, decoded.source)


def test_thread_parser_keeps_original_fields_references_and_aa_whitespace() -> None:
    html = "".join(
        (
            "<!doctype html><html><head><title>Test thread - Test board</title></head><body>",
            '<dl><dt><a name="1"></a>1 ：普通の名無しさん ：2024/01/02(火) 03:04:05 ID:abc123</dt>',
            "<dd> 　AA &amp; text<br>　　　　◆quoted ",
            '<a href="/bbs/read.cgi/otaku/12368/1405436444/2">&gt;&gt;2</a>&nbsp; </dd>',
            "</dl></body></html>",
        )
    )

    page = ShitarabaAdapter().parse(_context(_THREAD_URL, html), "thread")

    assert page.status == "succeeded"
    assert page.thread_identity is not None
    assert (page.thread_identity.board_key, page.thread_identity.thread_key) == (
        "otaku/12368",
        "1405436444",
    )
    assert len(page.posts) == 1
    post = page.posts[0]
    assert post.original_number == 1
    assert post.name == "普通の名無しさん"
    assert post.datetime_raw == "2024/01/02(火) 03:04:05"
    assert post.uid == "abc123"
    assert post.body == " 　AA & text\n　　　　◆quoted >>2\u00a0 "
    assert post.references[0].kind == "quote"
    assert post.references[0].target_number == 2


def test_thread_parser_retains_duplicate_and_unknown_numbers_without_reindexing() -> None:
    html = """<html><title>Test thread</title><dl>
    <dt>4 ：◆tripA ：2024/01/02 03:04:05 uid1</dt><dd>first</dd>
    <dt>4 ：◆tripB ：2024/01/02 03:05:05 uid2</dt><dd>duplicate</dd>
    <dt>番号なし ：名無しさん</dt><dd>unknown</dd>
    </dl></html>"""

    page = ShitarabaAdapter().parse(_context(_THREAD_URL, html), "thread")

    assert page.status == "partial"
    assert [post.original_number for post in page.posts] == [4, 4, None]
    assert [post.body for post in page.posts] == ["first", "duplicate", "unknown"]
    assert {diagnostic.code for diagnostic in page.diagnostics} >= {
        "duplicate_post_number",
        "post_number_unknown",
    }


def test_thread_parser_handles_large_archives_without_dt_dd_end_tags() -> None:
    post_count = 600
    post_markup = "".join(
        "<dt>"
        f'<a name="post-{number}"></a>'
        f"{number} ：Name{number} ◆trip{number} ：2024/01/02(火) 03:04:05 ID:uid{number}"
        f"<dd> 　AA{number}&nbsp;&amp;<br>\tline "
        for number in range(1, post_count + 1)
    )
    html = f"<html><title>Test archive</title><dl>{post_markup}</dl></html>"

    page = ShitarabaAdapter().parse(_context(_THREAD_URL, html), "thread")

    assert ShitarabaAdapter.revision == "3"
    assert page.status == "succeeded"
    assert len(page.posts) == post_count
    first, last = page.posts[0], page.posts[-1]
    assert (first.original_number, first.name, first.trip, first.datetime_raw, first.uid) == (
        1,
        "Name1",
        "◆trip1",
        "2024/01/02(火) 03:04:05",
        "uid1",
    )
    assert (last.original_number, last.name, last.trip, last.datetime_raw, last.uid) == (
        post_count,
        f"Name{post_count}",
        f"◆trip{post_count}",
        "2024/01/02(火) 03:04:05",
        f"uid{post_count}",
    )
    assert first.body == " 　AA1\u00a0&\n\tline "
    assert last.body == f" 　AA{post_count}\u00a0&\n\tline "
    assert all(not post.body_missing for post in page.posts)


def test_thread_page_without_post_boundaries_is_not_an_empty_success() -> None:
    page = ShitarabaAdapter().parse(
        _context(_THREAD_URL, "<html><title>Test thread</title><p>unrecognized</p></html>"),
        "thread",
    )

    assert page.status == "failed"
    assert page.posts == ()
    assert any(item.code == "post_boundaries_not_found" for item in page.diagnostics)


def test_board_index_extracts_thread_titles_and_preserves_duplicate_occurrences() -> None:
    url = "https://jbbs.shitaraba.net/otaku/12368/"
    html = """<html><title>Test board</title><table>
      <tr><td><a href="/bbs/read.cgi/otaku/12368/1405436444/l50">1</a>
      <a href="#1">First thread (20)</a></td></tr>
      <tr><td><a href="http://jbbs.livedoor.jp/bbs/read.cgi/otaku/12368/1405436444/5">2</a>
      <a href="#2">First thread (20)</a></td></tr>
    </table></html>"""

    page = ShitarabaAdapter().parse(_context(url, html), "board_index")

    assert page.status == "succeeded"
    assert [entry.title for entry in page.board_entries] == [
        "First thread (20)",
        "First thread (20)",
    ]
    assert [entry.thread_identity.thread_key for entry in page.board_entries] == [
        "1405436444",
        "1405436444",
    ]
    assert [entry.ordinal for entry in page.board_entries] == [1, 2]


def test_shitaraba_url_variants_share_identity_but_keep_canonical_thread_url() -> None:
    archive_url = (
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1405436444/100-200"
        "?from=1#reply"
    )
    live_url = "http://jbbs.livedoor.jp/bbs/read.cgi/otaku/12368/1405436444/32"

    archive = thread_identity_from_url(archive_url)
    live = thread_identity_from_url(live_url)

    assert archive == live
    assert archive is not None
    assert archive.canonical_url == (
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1405436444/"
    )


def test_post_references_do_not_treat_bare_thread_key_as_reply_number() -> None:
    html = "".join(
        (
            "<html><title>Thread</title><dl>",
            "<dt>1 名前：Alice</dt><dd>",
            '<a href="/bbs/read.cgi/otaku/12368/1405436444/">thread</a> ',
            '<a href="/bbs/read.cgi/otaku/12368/1405436444/27-31">replies</a> ',
            '<a href="https://example.test/docs/404">guide</a> &gt;&gt;8',
            "</dd></dl></html>",
        )
    )

    page = ShitarabaAdapter().parse(_context(_THREAD_URL, html), "thread")

    references = {reference.text: reference for reference in page.posts[0].references}
    assert references["thread"].kind == "link"
    assert references["thread"].target_number is None
    assert references["replies"].kind == "quote"
    assert references["replies"].target_number == 27
    assert references["guide"].kind == "link"
    assert references["guide"].target_number is None
    assert references[">>8"].kind == "quote"
    assert references[">>8"].target_number == 8


def test_text_content_ignores_comments_and_preserves_visible_whitespace() -> None:
    node = parse_document("<dd>  AA<!--not visible-->  <br>\tpost</dd>").dd

    assert isinstance(node, Tag)
    assert text_content(node) == "  AA \n\tpost"


def test_unconfirmed_deletion_words_in_dialogue_are_not_classified_as_deleted() -> None:
    assert is_deleted('The character said "deleted" during the dialogue.') is False
    assert is_deleted("『削除されたレス』という言葉が出てくる。") is False


def test_storage_cgi_board_identity_accepts_query_variants() -> None:
    storage_url = "https://jbbs.shitaraba.net/bbs/storage.cgi/otaku/12368/"
    query_url = f"{storage_url}?page=2&view=all"
    adapter = ShitarabaAdapter()

    assert board_identity_from_url(storage_url) == ("shitaraba", "otaku/12368")
    assert board_identity_from_url(query_url) == ("shitaraba", "otaku/12368")
    assert adapter.recognizes(query_url)
    assert adapter.page_kind_for_url(query_url) == "board_index"
    page = adapter.parse(
        _context(
            query_url,
            '<table><tr><td><a href="/bbs/read.cgi/otaku/12368/1405436444/">1</a>'
            '<a href="#1">Thread title</a></td></tr></table>',
        ),
        "board_index",
    )
    assert page.status == "succeeded"
    assert page.board_entries[0].thread_identity.thread_key == "1405436444"
