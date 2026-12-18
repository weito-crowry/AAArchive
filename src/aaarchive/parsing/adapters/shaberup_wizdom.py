"""shaberup wizdom板のread.cgiスレッドを共通モデルへ変換する。"""

import re
from collections import Counter
from urllib.parse import urlsplit

from aaarchive.parsing.html import document_title, parse_document, text_content
from aaarchive.parsing.models import (
    AdapterContext,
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

_HOST = "shaberup.xsrv.jp"
_THREAD_PATH = re.compile(
    r"^/bbs/test/read\.cgi/wizdom/(?P<thread>\d+)"
    r"(?:/(?P<response_range>\d+(?:-\d+)?))?/?$"
)


def thread_identity_from_url(url: str) -> ThreadIdentity | None:
    """http/httpsとレス範囲をcanonical identityから分離する。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    if parts.hostname is None or parts.hostname.lower() != _HOST:
        return None
    match = _THREAD_PATH.fullmatch(parts.path)
    if match is None:
        return None
    thread_key = match.group("thread")
    canonical_url = f"https://{_HOST}/bbs/test/read.cgi/wizdom/{thread_key}/"
    return ThreadIdentity("shaberup", "wizdom", thread_key, canonical_url)


class ShaberupWizdomAdapter:
    adapter_id = "shaberup_wizdom"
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
                        "The shaberup wizdom adapter parses thread pages only.",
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
                    "The HTML has no resolvable shaberup wizdom thread URL.",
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
                        "A shaberup post boundary was found without a recognized number.",
                        f"dt:{ordinal}",
                    )
                )
            if body_node is None:
                diagnostics.append(
                    Diagnostic(
                        "post_body_missing",
                        "warning",
                        "A shaberup post header has no following dd body.",
                        f"dt:{ordinal}",
                    )
                )

        if not posts:
            diagnostics.append(
                Diagnostic(
                    "post_boundaries_not_found",
                    "error",
                    "The document did not contain shaberup dt/dd post boundaries.",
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
        status: ParseStatus = "partial" if diagnostics else "succeeded"
        return ParsePage(
            "thread",
            status,
            title=title,
            thread_identity=identity,
            posts=tuple(posts),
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
