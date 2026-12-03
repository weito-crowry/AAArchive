from pathlib import Path

from aaarchive.database import connect_database
from aaarchive.parsing.adapters.yarufox import YarufoxAdapter, thread_identity_from_url
from aaarchive.parsing.repository import ParseRepository
from aaarchive.parsing.service import ParseService
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_URL = "https://yarufox.sakura.ne.jp/FOX/kako/1577/15775/1577544220.html"
_FIXTURE = Path(__file__).parent / "fixtures" / "yarufox_thread.html"


def test_yarufox_thread_identity_uses_archive_thread_id() -> None:
    identity = thread_identity_from_url(f"{_URL}?view=archive#post-1")

    assert identity is not None
    assert identity.provider == "yarufox"
    assert identity.board_key == "FOX"
    assert identity.thread_key == "1577544220"
    assert identity.canonical_url == _URL
    assert YarufoxAdapter().recognizes(_URL)
    assert not YarufoxAdapter().recognizes("https://yarufox.sakura.ne.jp/FOX/kako/")
    assert not YarufoxAdapter().recognizes(
        "https://other.example/FOX/kako/1577/15775/1577544220.html"
    )
    assert not YarufoxAdapter().recognizes(
        "https://yarufox.sakura.ne.jp/FOX/kako/1576/15775/1577544220.html"
    )


def test_yarufox_parse_flows_through_registry_and_persists_posts_and_links(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "YaruFox fixture")
    content = _FIXTURE.read_bytes()
    artifact = RawStore(workspace.root).store(content)
    fetch = workspace.record_fetch(
        source_kind="http",
        requested_url=_URL,
        final_url=_URL,
        import_name=None,
        started_at="2026-12-04T00:00:00+00:00",
        finished_at="2026-12-04T00:00:01+00:00",
        status="succeeded",
        artifact=artifact,
        content_type="text/html; charset=utf-8",
        charset_hint="utf-8",
    )

    result = ParseService(workspace).parse_fetch(fetch.id)
    page = ParseRepository(workspace).get_page(result.record.id, include_body=True)

    assert result.record.adapter_id == "yarufox"
    assert result.record.adapter_revision == "1"
    assert result.record.page_kind == "thread"
    assert result.record.status == "succeeded"
    assert result.record.record_count == 2
    assert page is not None
    assert page.title == "架空作品のログ 25スレ目"
    assert page.thread_identity is not None
    assert page.thread_identity.thread_key == "1577544220"
    assert [post.original_number for post in page.posts] == [1000, 1001]
    assert page.posts[0].name is None
    assert page.posts[0].trip == "◆TESTtrip"
    assert page.posts[0].datetime_raw == "2025/01/02(木) 03:04:05"
    assert page.posts[0].uid == "test001"
    assert page.posts[0].body == " 　AA & line\n　次の行 \t末尾 >>1001"
    assert page.posts[0].references[0].kind == "quote"
    assert page.posts[0].references[0].target_number == 1001
    assert page.posts[1].name == "架空さん"
    assert page.posts[1].trip == "◆FAKEtrip"
    assert page.posts[1].uid == "test002"
    assert [link.purpose for link in page.source_links] == [
        "board_index_candidate",
        "archive_index_candidate",
    ]
    assert [link.url for link in page.source_links] == [
        "https://yarufox.sakura.ne.jp/FOX/",
        "https://yarufox.sakura.ne.jp/FOX/kako/",
    ]
    with connect_database(workspace.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM source_link_candidates").fetchone()[0] == 2
