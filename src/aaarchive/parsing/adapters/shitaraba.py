"""したらば掲示板一覧・過去ログの共通モデル解析。"""

import re
from collections import Counter
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from aaarchive.parsing.html import document_title, parse_document, resolved_http_url, text_content
from aaarchive.parsing.models import (
    AdapterContext,
    BoardIndexEntry,
    Diagnostic,
    PageKind,
    ParsePage,
    ParseStatus,
    PostObservation,
    ThreadIdentity,
)
from aaarchive.parsing.post import (
    following_dd,
    header_fields,
    is_deleted,
    post_locator,
    post_references,
)

_HOSTS = frozenset({"jbbs.shitaraba.net", "jbbs.livedoor.jp"})
_THREAD_PATH = re.compile(
    r"^/bbs/read(?:_archive)?\.cgi/(?P<board>[A-Za-z0-9_-]+/\d+)/"
    r"(?P<thread>\d+)(?:/.*)?$"
)
_BOARD_PATH = re.compile(r"^/(?P<board>[A-Za-z0-9_-]+/\d+)/?$")
_STORAGE_PATH = re.compile(r"^/bbs/storage\.cgi/(?P<board>[A-Za-z0-9_-]+/\d+)/?$")


def thread_identity_from_url(url: str) -> ThreadIdentity | None:
    """ホスト、read形式、範囲、queryに依存しないしたらばthread identity。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.hostname is None or parts.hostname.lower() not in _HOSTS:
        return None
    match = _THREAD_PATH.fullmatch(parts.path)
    if match is None:
        return None
    board_key = match.group("board")
    thread_key = match.group("thread")
    canonical_url = f"https://jbbs.shitaraba.net/bbs/read_archive.cgi/{board_key}/{thread_key}/"
    return ThreadIdentity("shitaraba", board_key, thread_key, canonical_url)


def board_identity_from_url(url: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.hostname is None or parts.hostname.lower() not in _HOSTS:
        return None
    match = _BOARD_PATH.fullmatch(parts.path) or _STORAGE_PATH.fullmatch(parts.path)
    if match is None:
        return None
    return "shitaraba", match.group("board")


class ShitarabaAdapter:
    adapter_id = "shitaraba"
    revision = "3"
    page_kinds: tuple[PageKind, ...] = ("board_index", "thread")

    def recognizes(self, url: str) -> bool:
        return board_identity_from_url(url) is not None or thread_identity_from_url(url) is not None

    def page_kind_for_url(self, url: str) -> PageKind | None:
        if thread_identity_from_url(url) is not None:
            return "thread"
        if board_identity_from_url(url) is not None:
            return "board_index"
        return None

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
        soup = parse_document(context.text)
        if page_kind == "board_index":
            return self._parse_board_index(context, soup)
        if page_kind == "thread":
            return self._parse_thread(context, soup)
        return ParsePage(
            page_kind,
            "failed",
            diagnostics=(
                Diagnostic(
                    "page_kind_unsupported", "error", "Shitaraba does not parse this page kind."
                ),
            ),
        )

    def _parse_board_index(self, context: AdapterContext, soup: BeautifulSoup) -> ParsePage:
        entries: list[BoardIndexEntry] = []
        for anchor in soup.find_all("a", href=True):
            href = anchor.get("href")
            if not isinstance(href, str):
                continue
            resolved = resolved_http_url(context.final_url, href)
            identity = None if resolved is None else thread_identity_from_url(resolved)
            if identity is None or resolved is None:
                continue
            display_text = anchor.get_text(" ", strip=True)
            row = anchor.find_parent("tr")
            title = _board_entry_title(anchor, row, display_text)
            entries.append(
                BoardIndexEntry(len(entries) + 1, resolved, title, display_text, identity)
            )
        title = document_title(soup)
        if not entries:
            return ParsePage(
                "board_index",
                "failed",
                title=title,
                diagnostics=(
                    Diagnostic(
                        "board_entries_not_found",
                        "error",
                        "No Shitaraba thread links were recognized on this board index.",
                    ),
                ),
            )
        return ParsePage("board_index", "succeeded", title=title, board_entries=tuple(entries))

    def _parse_thread(self, context: AdapterContext, soup: BeautifulSoup) -> ParsePage:
        identity_url = context.final_url or context.requested_url
        identity = None if identity_url is None else thread_identity_from_url(identity_url)
        title = _thread_title(document_title(soup))
        _normalize_omitted_post_end_tags(soup)
        diagnostics: list[Diagnostic] = []
        if identity is None:
            diagnostics.append(
                Diagnostic(
                    "thread_identity_unresolved",
                    "warning",
                    "The HTML has no resolvable Shitaraba thread URL.",
                )
            )

        posts: list[PostObservation] = []
        for ordinal, header in enumerate(soup.find_all("dt"), start=1):
            body_node = following_dd(header)
            header_raw = text_content(header)
            number, number_raw, name, trip, email, datetime_raw, uid = header_fields(
                header_raw, header
            )
            body = "" if body_node is None else text_content(body_node)
            locator = post_locator(header, ordinal)
            posts.append(
                PostObservation(
                    ordinal,
                    number,
                    number_raw,
                    header_raw,
                    name,
                    trip,
                    email,
                    datetime_raw,
                    None,
                    uid,
                    body,
                    locator,
                    is_deleted(body),
                    post_references(
                        body_node,
                        body,
                        context.final_url,
                        identity_resolver=thread_identity_from_url,
                    ),
                    body_node is None,
                )
            )
            if number is None:
                diagnostics.append(
                    Diagnostic(
                        "post_number_unknown",
                        "warning",
                        "Post boundary was found but its original number was not recognized.",
                        f"dt:{ordinal}",
                    )
                )
            if body_node is None:
                diagnostics.append(
                    Diagnostic(
                        "post_body_missing",
                        "warning",
                        "A post header has no following dd body.",
                        f"dt:{ordinal}",
                    )
                )

        if not posts:
            diagnostics.append(
                Diagnostic(
                    "post_boundaries_not_found",
                    "error",
                    "The document did not contain recognizable dt post boundaries.",
                )
            )
            return ParsePage(
                "thread",
                "failed",
                title=title,
                thread_identity=identity,
                diagnostics=tuple(diagnostics),
            )

        numbers = [post.original_number for post in posts if post.original_number is not None]
        duplicates = sorted(number for number, count in Counter(numbers).items() if count > 1)
        for number in duplicates:
            diagnostics.append(
                Diagnostic(
                    "duplicate_post_number",
                    "warning",
                    f"Original post number {number} occurs more than once.",
                    str(number),
                )
            )
        unique_numbers = sorted(set(numbers))
        for previous, current in zip(unique_numbers, unique_numbers[1:]):
            if current - previous > 1:
                diagnostics.append(
                    Diagnostic(
                        "post_number_gap",
                        "warning",
                        f"Original post numbers {previous + 1}-{current - 1} were not observed.",
                        f"{previous + 1}-{current - 1}",
                    )
                )

        status: ParseStatus = "partial" if diagnostics else "succeeded"
        return ParsePage(
            "thread",
            status,
            title=title,
            thread_identity=identity,
            posts=tuple(posts),
            diagnostics=tuple(diagnostics),
        )


def _normalize_omitted_post_end_tags(soup: BeautifulSoup) -> None:
    """Flatten only the verified nested dt/dd chain caused by omitted end tags."""
    for definition_list in soup.find_all("dl"):
        boundaries = definition_list.find_all(["dt", "dd"])
        headers = [node for node in boundaries if node.name == "dt"]
        bodies = [node for node in boundaries if node.name == "dd"]
        if not headers or len(headers) != len(bodies):
            continue

        pairs = tuple(zip(headers, bodies, strict=True))
        valid_pairs = True
        for header, body in pairs:
            direct_bodies = tuple(
                child for child in header.children if isinstance(child, Tag) and child.name == "dd"
            )
            if len(direct_bodies) != 1 or direct_bodies[0] is not body:
                valid_pairs = False
                break
        if not valid_pairs:
            continue

        valid_chain = True
        for index, (_, body) in enumerate(pairs):
            nested_headers = tuple(
                child for child in body.children if isinstance(child, Tag) and child.name == "dt"
            )
            if index == len(pairs) - 1:
                if nested_headers:
                    valid_chain = False
                    break
            elif len(nested_headers) != 1 or nested_headers[0] is not headers[index + 1]:
                valid_chain = False
                break
        if not valid_chain:
            continue

        expected_boundaries = tuple(node for pair in pairs for node in pair)
        if len(boundaries) != len(expected_boundaries) or any(
            actual is not expected
            for actual, expected in zip(boundaries, expected_boundaries, strict=True)
        ):
            continue

        for node in reversed(boundaries):
            node.extract()
        for node in boundaries:
            definition_list.append(node)


def _board_entry_title(anchor: Tag, row: Tag | None, display_text: str) -> str | None:
    if row is None:
        return display_text or None
    for candidate in row.find_all("a", href=True):
        if candidate is anchor:
            continue
        text = candidate.get_text(" ", strip=True)
        href = candidate.get("href")
        if text and isinstance(href, str) and href.strip().startswith("#"):
            return text
    cells = row.find_all(["td", "th"])
    if cells:
        text = cells[-1].get_text(" ", strip=True)
        return text or display_text or None
    return display_text or None


def _thread_title(title: str | None) -> str | None:
    if title is None:
        return None
    return title.split(" - ", maxsplit=1)[0].strip() or None
