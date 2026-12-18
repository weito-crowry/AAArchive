from pathlib import Path

from aaarchive.links import decode_html_detailed
from aaarchive.parsing.adapters.shaberup_wizdom import (
    ShaberupWizdomAdapter,
    thread_identity_from_url,
)
from aaarchive.parsing.models import AdapterContext
from aaarchive.parsing.registry import default_adapter_registry

_URL = "https://shaberup.xsrv.jp/bbs/test/read.cgi/wizdom/1595499793/"
_FIXTURE = Path(__file__).parent / "fixtures" / "shaberup_wizdom_thread.html"


def test_registry_recognizes_thread_url_variants_and_canonicalizes_range() -> None:
    registry = default_adapter_registry()
    urls = (
        _URL,
        "http://shaberup.xsrv.jp/bbs/test/read.cgi/wizdom/1595499793/1-100",
        "https://shaberup.xsrv.jp/bbs/test/read.cgi/wizdom/1595499793/100/?page=2#reply",
    )

    for url in urls:
        selection = registry.select(url)
        assert isinstance(selection.adapter, ShaberupWizdomAdapter)
        assert selection.page_kind == "thread"

    identities = tuple(thread_identity_from_url(url) for url in urls)
    assert identities[0] == identities[1] == identities[2]
    assert identities[0] is not None
    assert identities[0].provider == "shaberup"
    assert identities[0].board_key == "wizdom"
    assert identities[0].thread_key == "1595499793"
    assert identities[0].canonical_url == _URL
    assert not ShaberupWizdomAdapter().recognizes(
        "https://example.com/bbs/test/read.cgi/wizdom/1595499793/"
    )
    assert not ShaberupWizdomAdapter().recognizes(
        "https://shaberup.xsrv.jp/bbs/test/read.cgi/other/1595499793/"
    )


def test_thread_fixture_decodes_shift_jis_and_preserves_post_fields_and_aa() -> None:
    fixture_text = _FIXTURE.read_text(encoding="utf-8")
    decoded = decode_html_detailed(fixture_text.encode("cp932"))
    context = AdapterContext(_URL, _URL, decoded.text, decoded.encoding, decoded.source)

    page = ShaberupWizdomAdapter().parse(context, "thread")

    assert decoded.encoding == "cp932"
    assert decoded.source == "meta"
    assert decoded.warnings == ()
    assert page.status == "succeeded"
    assert page.title == "あさねこの投下部屋175"
    assert page.thread_identity is not None
    assert page.thread_identity.canonical_url == _URL
    assert len(page.posts) == 2
    first = page.posts[0]
    assert (
        first.original_number,
        first.name,
        first.trip,
        first.email,
        first.datetime_raw,
        first.uid,
    ) == (
        1,
        "あさねこ",
        "◆tC1gMIWp2k",
        "sage",
        "2020/07/23(木) 19:23:13",
        "EoLRp9X/",
    )
    assert first.body == "　AA① & text\n\t◆quoted\u00a0 "
    assert page.posts[1].original_number == 2
    assert page.posts[1].name == "名無しさん"
