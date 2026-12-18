import pytest

from aaarchive.errors import HTMLDecodeError
from aaarchive.links import decode_html_detailed


def test_html_decoder_records_euc_jp_meta_source() -> None:
    content = '<meta charset="euc-jp"><p>したらば</p>'.encode("euc-jp")

    decoded = decode_html_detailed(content)

    assert decoded.text == '<meta charset="euc-jp"><p>したらば</p>'
    assert decoded.encoding == "euc_jp"
    assert decoded.source == "meta"
    assert decoded.warnings == ()


def test_shift_jis_meta_falls_back_to_cp932_extension_without_data_loss() -> None:
    html = '<meta charset="Shift_JIS"><p>①「日本語」</p>'

    decoded = decode_html_detailed(html.encode("cp932"))

    assert decoded.text == html
    assert decoded.encoding == "cp932"
    assert decoded.source == "meta"
    assert decoded.warnings == ()


def test_explicit_encoding_precedes_conflicting_http_hint() -> None:
    content = "<p>したらば</p>".encode("cp932")

    decoded = decode_html_detailed(content, charset_hint="euc-jp", encoding_override="cp932")

    assert decoded.text == "<p>したらば</p>"
    assert decoded.encoding == "cp932"
    assert decoded.source == "override"
    assert "charset_declaration_conflict" in decoded.warnings


def test_html_decoder_rejects_bytes_without_lossy_fallback() -> None:
    with pytest.raises(HTMLDecodeError):
        decode_html_detailed(b"\xff\xfe\x00\x00\x80")
