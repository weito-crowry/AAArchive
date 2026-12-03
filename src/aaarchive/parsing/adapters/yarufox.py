"""やる夫FOXの確認済み過去ログ形式をI2共通モデルへ変換する。"""

import re
from collections import Counter
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from aaarchive.parsing.html import document_title, parse_document, resolved_http_url, text_content
from aaarchive.parsing.models import (
    AdapterContext,
    Diagnostic,
    PageKind,
    ParsePage,
    ParseStatus,
    PostObservation,
    SourceLinkCandidate,
    ThreadIdentity,
)
from aaarchive.parsing.post import (
    following_dd,
    header_fields,
    is_deleted,
    post_locator,
    post_references,
)

_HOST = "yarufox.sakura.ne.jp"
_THREAD_PATH = re.compile(
    r"^/FOX/kako/(?P<archive_prefix4>\d{4})/(?P<archive_prefix5>\d{5})/"
    r"(?P<thread>\d{10})\.html$"
)


def thread_identity_from_url(url: str) -> ThreadIdentity | None:
    """実測したFOX過去ログURLから、ページのqueryに依存しないidentityを返す。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or parts.hostname is None:
        return None
    if parts.hostname.lower() != _HOST:
        return None
    match = _THREAD_PATH.fullmatch(parts.path)
    if match is None:
        return None
    thread_key = match.group("thread")
    if match.group("archive_prefix4") != thread_key[:4]:
        return None
    if match.group("archive_prefix5") != thread_key[:5]:
        return None
    canonical_url = f"https://{_HOST}{parts.path}"
    return ThreadIdentity("yarufox", "FOX", thread_key, canonical_url)


class YarufoxAdapter:
    adapter_id = "yarufox"
    revision = "1"
    page_kinds: tuple[PageKind, ...] = ("thread",)

    def recognizes(self, url: str) -> bool:
        return thread_identity_from_url(url) is not None

    def page_kind_for_url(self, url: str) -> PageKind | None:
        return "thread" if self.recognizes(url) else None

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
        if page_kind != "thread":
            return ParsePage(
                page_kind,
                "failed",
                diagnostics=(
                    Diagnostic(
                        "page_kind_unsupported",
                        "error",
                        "YaruFox parses the verified archived thread page kind only.",
                    ),
                ),
            )

        soup = parse_document(context.text)
        identity_url = context.final_url or context.requested_url
        identity = None if identity_url is None else thread_identity_from_url(identity_url)
        title = document_title(soup)
        diagnostics: list[Diagnostic] = []
        if identity is None:
            diagnostics.append(
                Diagnostic(
                    "thread_identity_unresolved",
                    "warning",
                    "The HTML has no resolvable YaruFox archived thread URL.",
                )
            )

        posts: list[PostObservation] = []
        ordinal = 0
        for definition_list in soup.find_all("dl"):
            for header in definition_list.find_all("dt", recursive=False):
                ordinal += 1
                body_node = following_dd(header)
                header_raw = text_content(header)
                number, number_raw, name, trip, email, datetime_raw, uid = header_fields(
                    header_raw, header
                )
                body = "" if body_node is None else text_content(body_node)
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
                        post_locator(header, ordinal),
                        is_deleted(body),
                        post_references(
                            body_node,
                            body,
                            identity_url,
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
                            "A YaruFox post boundary was found without a recognized number.",
                            f"dt:{ordinal}",
                        )
                    )
                if body_node is None:
                    diagnostics.append(
                        Diagnostic(
                            "post_body_missing",
                            "warning",
                            "A YaruFox post header has no following dd body.",
                            f"dt:{ordinal}",
                        )
                    )

        if not posts:
            diagnostics.append(
                Diagnostic(
                    "post_boundaries_not_found",
                    "error",
                    "The document did not contain YaruFox dl/dt/dd post boundaries.",
                )
            )
            return ParsePage(
                "thread",
                "failed",
                title=title,
                thread_identity=identity,
                diagnostics=tuple(diagnostics),
            )

        diagnostics.extend(_number_diagnostics(posts))
        source_links = _navigation_candidates(soup, identity_url)
        status: ParseStatus = "partial" if diagnostics else "succeeded"
        return ParsePage(
            "thread",
            status,
            title=title,
            thread_identity=identity,
            posts=tuple(posts),
            source_links=source_links,
            diagnostics=tuple(diagnostics),
        )


def _number_diagnostics(posts: list[PostObservation]) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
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
    return diagnostics


def _navigation_candidates(
    soup: BeautifulSoup, page_url: str | None
) -> tuple[SourceLinkCandidate, ...]:
    candidates: list[SourceLinkCandidate] = []
    seen: set[tuple[str, str]] = set()
    for anchor in soup.find_all("a", href=True):
        if anchor.find_parent(["dt", "dd"]) is not None:
            continue
        href = anchor.get("href")
        resolved = resolved_http_url(page_url, href) if isinstance(href, str) else None
        if resolved is None:
            continue
        try:
            parts = urlsplit(resolved)
        except ValueError:
            continue
        if parts.hostname is None or parts.hostname.lower() != _HOST:
            continue
        if parts.path == "/FOX/":
            purpose = "board_index_candidate"
        elif parts.path == "/FOX/kako/":
            purpose = "archive_index_candidate"
        else:
            continue
        key = (resolved, purpose)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            SourceLinkCandidate(
                "thread",
                1,
                len(candidates) + 1,
                resolved,
                purpose,
                text_content(anchor),
            )
        )
    return tuple(candidates)
