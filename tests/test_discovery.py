from pathlib import Path

from aaarchive.database import connect_database
from aaarchive.discovery.service import DiscoveryService
from aaarchive.parsing.service import ParseService
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_ORIGINAL_URL = "https://jbbs.shitaraba.net/bbs/read.cgi/otaku/12368/1700000001/"
_ARTICLE_URL = "https://yarucha.blog.fc2.com/blog-entry-123.html"
_STAMP = "2026-12-02T00:00:00+00:00"


def _parse(workspace: Workspace, url: str, html: str) -> int:
    artifact = RawStore(workspace.root).store(html.encode("utf-8"))
    fetch = workspace.record_fetch(
        source_kind="http",
        requested_url=url,
        final_url=url,
        import_name=None,
        started_at=_STAMP,
        finished_at=_STAMP,
        status="succeeded",
        artifact=artifact,
    )
    return ParseService(workspace).parse_fetch(fetch.id).record.id


def test_search_threads_filters_and_pages_saved_board_observations(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "検索fixture")
    index_id = _parse(
        workspace,
        "https://jbbs.shitaraba.net/otaku/12368/",
        """<html><title>板</title><a href="/bbs/read.cgi/otaku/12368/1700000001/">夜の話</a>
        <a href="/bbs/read.cgi/otaku/12368/1700000002/">昼の話</a></html>""",
    )
    service = DiscoveryService(workspace)

    night = service.search_threads(title_contains="夜")
    page = service.search_threads(
        board_key_contains="otaku/12368",
        thread_key_contains="170000000",
        limit=1,
        offset=1,
    )

    assert night.total == 1
    assert night.items[0].title == "夜の話"
    assert any(f"@parse:{index_id}" in ref for ref in night.items[0].observation_refs)
    assert page.total == 2
    assert len(page.items) == 1
    assert page.items[0].thread_key == "1700000002"


def test_search_posts_filters_original_and_listed_observations(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "投稿検索fixture")
    thread_parse = _parse(
        workspace,
        _ORIGINAL_URL,
        (
            "<html><title>原作thread</title>"
            "<dt>7 名前: Writer ◆Abc 2024/01/01(月) 12:00:00 ID:UID7</dt>"
            "<dd>original payload  AA</dd></html>"
        ),
    )
    article_parse = _parse(
        workspace,
        _ARTICLE_URL,
        """<html><title>転載記事</title><div class="aa">
        <dt>7 名前: Writer ◆Abc 2024/01/01(月) 12:00:00 ID:UID7</dt>
        <dd>listed payload  AA</dd></div></html>""",
    )
    service = DiscoveryService(workspace)

    original = service.search_posts(
        scope="original",
        number=7,
        trip_contains="Abc",
        uid_contains="UID7",
        datetime_contains="2024/01/01",
        body_contains="original payload",
        thread_key_contains="1700000001",
        limit=1,
    )
    listed = service.search_posts(scope="listed", body_contains="listed payload")

    assert original.total == 1
    assert original.items[0].parse_id == thread_parse
    assert original.items[0].reference.startswith("post_observation:")
    assert original.items[0].body_sample.startswith("original payload")
    assert listed.total == 1
    assert listed.items[0].parse_id == article_parse
    assert listed.items[0].reference.startswith("listed_post:")
    assert listed.items[0].body_state == "present"


def test_candidate_add_appends_evidence_and_deduplicates_thread_url(tmp_path: Path) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "候補fixture")
    article_parse = _parse(
        workspace,
        _ARTICLE_URL,
        """<html><div class="aa"><dt>1 名前: Writer</dt><dd>fixture body</dd></div></html>""",
    )
    with connect_database(workspace.db_path) as connection:
        listed_post_id = int(
            connection.execute(
                "SELECT id FROM listed_posts WHERE parse_id = ?", (article_parse,)
            ).fetchone()[0]
        )
    service = DiscoveryService(workspace)

    first = service.add_candidate(
        _ORIGINAL_URL,
        "Web search result",
        source_parse_id=article_parse,
        listed_post_id=listed_post_id,
        created_by="agent",
    )
    repeated = service.add_candidate(
        _ORIGINAL_URL + "?from=search",
        "Confirmed candidate title",
        reference_url="https://search.example.test/result/1",
        created_by="human",
    )
    listed = service.list_candidates(limit=10)
    status = service.status()

    assert first.id == repeated.id
    assert listed.total == 1
    assert listed.items[0].evidence_count == 2
    assert [item.reason for item in listed.items[0].recent_evidence] == [
        "Web search result",
        "Confirmed candidate title",
    ]
    assert status.candidate_count == 1


def test_thread_url_variant_updates_candidate_without_overwriting_decisions(
    tmp_path: Path,
) -> None:
    workspace = Workspace.init(tmp_path / "workspace", "候補URL identity fixture")
    service = DiscoveryService(workspace)
    candidate = service.add_candidate(_ORIGINAL_URL, "Located from a fictional search result")

    assert candidate.url == (
        "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1700000001/"
    )

    service.repository.update_candidate_status(_ORIGINAL_URL, "acquired")
    acquired = service.list_candidates().items[0]
    assert acquired.status == "acquired"

    for decision_status in ("adopted", "rejected", "hold"):
        with connect_database(workspace.db_path) as connection:
            with connection:
                connection.execute(
                    "UPDATE discovery_candidates SET status = ? WHERE id = ?",
                    (decision_status, candidate.id),
                )
        service.repository.update_candidate_status(_ORIGINAL_URL, "parsed")
        current = service.list_candidates().items[0]
        assert current.status == decision_status
