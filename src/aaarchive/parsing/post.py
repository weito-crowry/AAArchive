"""したらばと転載記事が共有する投稿header・本文観測処理。"""

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from aaarchive.parsing.html import resolved_http_url, text_content
from aaarchive.parsing.models import PostObservation, PostReference, ThreadIdentity

_NUMBER = re.compile(r"^\s*(\d{1,9})\s*[：:]?")
_DATETIME = re.compile(
    r"\d{4}[/-]\d{1,2}[/-]\d{1,2}(?:\([^)]{1,8}\))?"
    r"\s+\d{1,2}:\d{2}(?::\d{2})?"
)
_TRIP = re.compile(r"[◆◇][A-Za-z0-9_+./-]+")
_EMAIL = re.compile(r"<([^<>]+)>")
_QUOTE = re.compile(r">>\s*(\d+)")
_URL_NUMBER = re.compile(r"^(\d{1,9})(?:-(\d{1,9}))?$")
_LINE_POST_HEADER = re.compile(
    r"^(?P<header>[ \t]*\d{1,9}[ \t]*名前[：:][^\r\n]*"
    r"(?:投稿日|投稿日時|投稿時間)[：:][^\r\n]*)[ \t]*$",
    re.MULTILINE,
)
_LINE_POST_DATE_LABEL = re.compile(r"(?:投稿日|投稿日時|投稿時間)\s*[：:]")
_LINE_POST_EMPTY_MAIL_MARKER = re.compile(r"\[\s*\](?=\s*(?:投稿日|投稿日時|投稿時間)\s*[：:])")
IdentityResolver = Callable[[str], ThreadIdentity | None]


def following_dd(header: Tag) -> Tag | None:
    sibling = header.next_sibling
    while isinstance(sibling, NavigableString) and not str(sibling).strip():
        sibling = sibling.next_sibling
    return sibling if isinstance(sibling, Tag) and sibling.name == "dd" else None


def header_fields(
    header: str, node: Tag
) -> tuple[int | None, str | None, str | None, str | None, str | None, str | None, str | None]:
    number_match = _NUMBER.match(header)
    number_raw = None if number_match is None else number_match.group(1)
    number = None if number_raw is None else int(number_raw)
    remainder = header[number_match.end() :] if number_match is not None else header
    date_match = _DATETIME.search(remainder)
    author_text = remainder[: date_match.start()] if date_match is not None else remainder
    datetime_raw = None if date_match is None else date_match.group(0).strip()
    suffix = "" if date_match is None else remainder[date_match.end() :]

    email_match = _EMAIL.search(author_text)
    email = None if email_match is None else email_match.group(1)
    if email is None:
        email = next(
            (
                href[7:]
                for link in node.find_all("a", href=True)
                if isinstance((href := link.get("href")), str)
                and href.lower().startswith("mailto:")
            ),
            None,
        )
    if email_match is not None:
        author_text = author_text[: email_match.start()] + author_text[email_match.end() :]

    trip_match = _TRIP.search(author_text)
    trip = None if trip_match is None else trip_match.group(0)
    if trip_match is not None:
        author_text = author_text[: trip_match.start()] + author_text[trip_match.end() :]
    author_text = re.sub(r"(?:名前|name)\s*[：:]", "", author_text, flags=re.IGNORECASE)
    name = author_text.strip(" \t\r\n\u00a0\u3000：:") or None
    if name == trip:
        name = None

    uid_match = re.search(r"(?:\bID\s*[：:]?\s*)?([A-Za-z0-9][A-Za-z0-9+./_-]*)\s*$", suffix)
    uid = None if uid_match is None else uid_match.group(1)
    if uid is not None and uid.lower() in {"sage", "age", "sc"}:
        uid = None
    return number, number_raw, name, trip, email, datetime_raw, uid


def line_post_headers(body_text: str) -> tuple[re.Match[str], ...]:
    """番号・名前・投稿日が同じ行にある転載記事headerを順に返す。"""
    return tuple(_LINE_POST_HEADER.finditer(body_text))


def line_post_observations(
    soup: BeautifulSoup,
    body_text: str,
    headers: tuple[re.Match[str], ...],
    page_url: str,
    *,
    identity_resolver: IdentityResolver,
) -> tuple[PostObservation, ...]:
    """既存FC2転載記事と同じ改行境界で本文を分割し、投稿観測を作る。"""
    posts: list[PostObservation] = []
    empty_header = soup.new_tag("dt")
    for index, match in enumerate(headers):
        header_raw = match.group("header")
        normalized_header = _LINE_POST_EMPTY_MAIL_MARKER.sub("", header_raw)
        normalized_header = _LINE_POST_DATE_LABEL.sub(" ", normalized_header, count=1)
        fields = header_fields(normalized_header, empty_header)
        body_start = _after_line_break(body_text, match.end())
        next_header = headers[index + 1] if index + 1 < len(headers) else None
        body_end = (
            len(body_text)
            if next_header is None
            else _before_line_break(body_text, next_header.start())
        )
        body = body_text[body_start:body_end]
        ordinal = index + 1
        line_number = body_text.count("\n", 0, match.start()) + 1
        posts.append(
            PostObservation(
                ordinal,
                fields[0],
                None if fields[1] is None else str(fields[1]),
                header_raw,
                fields[2],
                fields[3],
                fields[4],
                fields[5],
                None,
                fields[6],
                body,
                f"line:{line_number}",
                is_deleted(body),
                post_references(
                    None,
                    body,
                    page_url,
                    identity_resolver=identity_resolver,
                ),
                body_missing=not body,
            )
        )
    return tuple(posts)


def _after_line_break(text: str, position: int) -> int:
    if text.startswith("\r\n", position):
        return position + 2
    return position + 1 if text.startswith("\n", position) else position


def _before_line_break(text: str, position: int) -> int:
    if text[:position].endswith("\r\n"):
        return position - 2
    return position - 1 if text[:position].endswith("\n") else position


def post_locator(header: Tag, ordinal: int) -> str:
    anchor = header.find("a", attrs={"name": True})
    if isinstance(anchor, Tag) and isinstance(anchor.get("name"), str):
        return f"name:{anchor['name']}"
    anchor = header.find("a", attrs={"id": True})
    if isinstance(anchor, Tag) and isinstance(anchor.get("id"), str):
        return f"id:{anchor['id']}"
    return f"dt:{ordinal}"


def is_deleted(body: str) -> bool:
    """本文だけでは削除表示を推定しない。確認済みの表記形式はまだない。"""
    return False


def post_references(
    body_node: Tag | None,
    body: str,
    page_url: str | None,
    *,
    identity_resolver: IdentityResolver | None = None,
) -> tuple[PostReference, ...]:
    references: list[PostReference] = []
    linked_quotes: set[tuple[str, int | None]] = set()
    if body_node is not None:
        for anchor in body_node.find_all("a", href=True):
            href = anchor.get("href")
            if not isinstance(href, str):
                continue
            url = resolved_http_url(page_url, href)
            if url is None:
                continue
            text = text_content(anchor)
            target_identity = None if identity_resolver is None else identity_resolver(url)
            number = _reference_number(text, url, target_identity)
            is_quote = bool(_QUOTE.search(text)) or (
                target_identity is not None and number is not None
            )
            references.append(
                PostReference(
                    "quote" if is_quote else "link",
                    text,
                    url,
                    None if target_identity is None else target_identity.board_key,
                    None if target_identity is None else target_identity.thread_key,
                    number,
                )
            )
            if is_quote:
                linked_quotes.add((text, number))
    for match in _QUOTE.finditer(body):
        pair = (match.group(0), int(match.group(1)))
        if pair not in linked_quotes:
            references.append(PostReference("quote", pair[0], None, target_number=pair[1]))
    return tuple(references)


def _reference_number(text: str, url: str, thread_identity: ThreadIdentity | None) -> int | None:
    match = _QUOTE.search(text)
    if match is not None:
        return int(match.group(1))
    if thread_identity is None or thread_identity.provider != "shitaraba":
        return None
    try:
        path_segments = [segment for segment in urlsplit(url).path.split("/") if segment]
    except ValueError:
        return None
    route = path_segments[:2]
    if route not in (["bbs", "read.cgi"], ["bbs", "read_archive.cgi"]):
        return None
    board_segments = thread_identity.board_key.split("/")
    identity_end = 2 + len(board_segments)
    if path_segments[2:identity_end] != board_segments:
        return None
    if (
        len(path_segments) <= identity_end
        or path_segments[identity_end] != thread_identity.thread_key
    ):
        return None
    response_segments = path_segments[identity_end + 1 :]
    if not response_segments:
        return None
    match = _URL_NUMBER.fullmatch(response_segments[0])
    return None if match is None else int(match.group(1))
