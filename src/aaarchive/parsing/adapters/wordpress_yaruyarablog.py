"""旧やるやらブログのWayback保存WordPress記事adapter。"""

import re
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from aaarchive.parsing.adapters.shitaraba import thread_identity_from_url
from aaarchive.parsing.html import document_title, parse_document, resolved_http_url, text_content
from aaarchive.parsing.models import (
    AdapterContext,
    ArticleObservation,
    Diagnostic,
    PageKind,
    ParsePage,
    SourceLinkCandidate,
)
from aaarchive.parsing.post import line_post_headers, line_post_observations

_ARCHIVE_HOST = "web.archive.org"
_ARTICLE_HOST = "yaruyarablog.com"
_CAPTURE_PATH = re.compile(r"^/web/(?P<timestamp>\d{14})(?:id_)?/(?P<original>http://[^?#]+)$")
_ARTICLE_PATH = re.compile(r"^/(?P<key>[a-z0-9][a-z0-9_-]*_entry\d+)\.html$")
_EXCLUDED_CONTENT = (
    "nav",
    ".nav",
    ".singlenavi",
    ".sns",
    ".ads-single-bottom",
    ".comment",
    ".comments",
    "#comments",
    "#comment-list",
    ".comment-list",
    ".comment-form",
    "#respond",
    "#wm-ipp",
    "#wm-ipp-base",
    "#wayback-toolbar",
    ".wayback-toolbar",
)


class WordPressYaruyarablogAdapter:
    adapter_id = "wordpress_yaruyarablog"
    revision = "1"
    page_kinds: tuple[PageKind, ...] = ("aggregator_article",)

    def recognizes(self, url: str) -> bool:
        return _wayback_article_identity(url) is not None

    def page_kind_for_url(self, url: str) -> PageKind | None:
        return "aggregator_article" if self.recognizes(url) else None

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
        if page_kind != "aggregator_article":
            return ParsePage(
                page_kind,
                "failed",
                diagnostics=(
                    Diagnostic(
                        "page_kind_unsupported",
                        "error",
                        "The WordPress adapter parses article pages only.",
                    ),
                ),
            )

        page_url = context.final_url or context.requested_url or ""
        identity = _wayback_article_identity(page_url)
        soup = parse_document(context.text)
        title = _document_article_title(soup)
        if identity is None:
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                diagnostics=(
                    Diagnostic(
                        "article_identity_unresolved",
                        "error",
                        "The URL is not a supported yaruyarablog.com Wayback article capture.",
                    ),
                ),
            )

        captures: list[tuple[Tag, Tag]] = []
        for article_node in soup.find_all("article"):
            if not isinstance(article_node, Tag):
                continue
            roots = [root for root in article_node.select(".aa, #aa") if isinstance(root, Tag)]
            if not roots:
                legacy_root = article_node.find(id="single_body")
                if isinstance(legacy_root, Tag):
                    roots = [legacy_root]
            captures.extend((article_node, root) for root in roots)
        if len(captures) != 1:
            code = "article_body_not_found" if not captures else "article_body_ambiguous"
            message = (
                "The article did not contain a recognized WordPress post body."
                if not captures
                else "More than one WordPress post body was found in the article."
            )
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                diagnostics=(Diagnostic(code, "error", message),),
            )

        article_node, content_root = captures[0]
        for selector in _EXCLUDED_CONTENT:
            for extra in tuple(content_root.select(selector)):
                extra.decompose()

        body_text = text_content(content_root)
        headers = line_post_headers(body_text)
        if not headers:
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                diagnostics=(
                    Diagnostic(
                        "listed_post_boundaries_not_found",
                        "error",
                        "The WordPress article body did not contain numbered post headers.",
                    ),
                ),
            )

        _, article_key, canonical_url = identity
        posts = line_post_observations(
            soup,
            body_text,
            headers,
            canonical_url,
            identity_resolver=thread_identity_from_url,
        )
        source_links, original_thread_url = _thread_links(content_root, canonical_url)
        diagnostics: list[Diagnostic] = []
        if title is None:
            diagnostics.append(
                Diagnostic(
                    "article_title_missing",
                    "warning",
                    "The WordPress article title was not found.",
                )
            )
        article = ArticleObservation(
            f"wordpress:{_ARTICLE_HOST}",
            article_key,
            canonical_url,
            title,
            _published_at(article_node),
            original_thread_url,
        )
        return ParsePage(
            "aggregator_article",
            "partial" if diagnostics else "succeeded",
            title=title,
            posts=posts,
            article=article,
            source_links=source_links,
            diagnostics=tuple(diagnostics),
        )


def _wayback_article_identity(url: str) -> tuple[str, str, str] | None:
    try:
        archive = urlsplit(url)
        archive_port = archive.port
    except ValueError:
        return None
    if (
        archive.scheme not in {"http", "https"}
        or archive.hostname is None
        or archive.hostname.lower() != _ARCHIVE_HOST
        or archive.username is not None
        or archive.password is not None
        or archive_port is not None
        or archive.query
        or archive.fragment
    ):
        return None

    capture = _CAPTURE_PATH.fullmatch(archive.path)
    if capture is None:
        return None
    try:
        datetime.strptime(capture.group("timestamp"), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    try:
        original = urlsplit(capture.group("original"))
        original_port = original.port
    except ValueError:
        return None
    if (
        original.scheme != "http"
        or original.hostname is None
        or original.hostname.lower() != _ARTICLE_HOST
        or original.username is not None
        or original.password is not None
        or original_port not in {None, 80}
        or original.query
        or original.fragment
    ):
        return None

    article_path = _ARTICLE_PATH.fullmatch(original.path)
    if article_path is None:
        return None
    canonical_url = f"http://{_ARTICLE_HOST}{original.path}"
    return capture.group("timestamp"), article_path.group("key"), canonical_url


def _document_article_title(soup: BeautifulSoup) -> str | None:
    article = soup.find("article")
    heading = article.find("h1") if isinstance(article, Tag) else None
    if isinstance(heading, Tag):
        title = " ".join(text_content(heading).split())
        if title:
            return title
    return document_title(soup, prefer_open_graph=True)


def _published_at(article: Tag) -> str | None:
    for selector in ("time[datetime]", ".published", ".entry-date", ".date"):
        node = article.select_one(selector)
        if not isinstance(node, Tag):
            continue
        value = node.get("datetime")
        result = value if isinstance(value, str) else text_content(node).strip()
        if result:
            return result
    return None


def _thread_links(
    content_root: Tag,
    canonical_url: str,
) -> tuple[tuple[SourceLinkCandidate, ...], str | None]:
    links: list[SourceLinkCandidate] = []
    original_thread_url: str | None = None
    for anchor in content_root.find_all("a", href=True):
        href = anchor.get("href")
        if not isinstance(href, str):
            continue
        resolved = resolved_http_url(canonical_url, href)
        if resolved is None or thread_identity_from_url(resolved) is None:
            continue
        if original_thread_url is None:
            original_thread_url = resolved
        links.append(
            SourceLinkCandidate(
                "article",
                1,
                len(links) + 1,
                resolved,
                "thread_candidate",
                " ".join(text_content(anchor).split()),
            )
        )
    return tuple(links), original_thread_url
