"""やる夫茶FC2記事本文のadapter。"""

import re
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
    PostObservation,
    SourceLinkCandidate,
)
from aaarchive.parsing.post import (
    following_dd,
    header_fields,
    is_deleted,
    post_locator,
    post_references,
)

_ARTICLE_PATH = re.compile(r"^/blog-entry-(?P<key>\d+)\.html$")
_PUBLISHED = re.compile(r"\[?(\d{4}/\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?)\]?")


class FC2ArticleAdapter:
    adapter_id = "fc2_yarucha"
    revision = "2"
    page_kinds: tuple[PageKind, ...] = ("aggregator_article",)

    def recognizes(self, url: str) -> bool:
        return self._article_key(url) is not None

    def page_kind_for_url(self, url: str) -> PageKind | None:
        return "aggregator_article" if self.recognizes(url) else None

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
        if page_kind != "aggregator_article":
            return ParsePage(
                page_kind,
                "failed",
                diagnostics=(
                    Diagnostic("page_kind_unsupported", "error", "FC2 adapter parses articles."),
                ),
            )
        soup = parse_document(context.text)
        page_url = context.final_url or context.requested_url or ""
        article_key = self._article_key(page_url)
        if article_key is None:
            return ParsePage(
                "aggregator_article",
                "failed",
                title=document_title(soup, prefer_open_graph=True),
                diagnostics=(
                    Diagnostic(
                        "article_identity_unresolved",
                        "error",
                        "The page URL does not contain a recognized FC2 article key.",
                    ),
                ),
            )

        canonical_url = _canonical_article_url(soup, page_url)
        title = document_title(soup, prefer_open_graph=True)
        published_at = _published_at(soup)
        content_root = soup.select_one(".aa")
        diagnostics: list[Diagnostic] = []
        posts: list[PostObservation] = []
        if isinstance(content_root, Tag):
            for ordinal, header in enumerate(content_root.find_all("dt"), start=1):
                body_node = following_dd(header)
                header_raw = text_content(header)
                number, number_raw, name, trip, email, datetime_raw, uid = header_fields(
                    header_raw, header
                )
                body = "" if body_node is None else text_content(body_node)
                if body_node is None:
                    diagnostics.append(
                        Diagnostic(
                            "listed_post_body_missing",
                            "warning",
                            "A listed post header has no following dd body.",
                            f"dt:{ordinal}",
                        )
                    )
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
                            page_url,
                            identity_resolver=thread_identity_from_url,
                        ),
                        body_node is None,
                    )
                )
        if not posts:
            diagnostics.append(
                Diagnostic(
                    "listed_post_boundaries_not_found",
                    "error",
                    "The article body did not contain recognized dt/dd listed posts.",
                )
            )
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                diagnostics=tuple(diagnostics),
            )

        source_links: list[SourceLinkCandidate] = []
        original_thread_url: str | None = None
        for ordinal, anchor in enumerate(soup.find_all("a", href=True), start=1):
            if isinstance(content_root, Tag) and content_root in anchor.parents:
                continue
            href = anchor.get("href")
            if not isinstance(href, str):
                continue
            resolved = resolved_http_url(page_url, href)
            if resolved is None or thread_identity_from_url(resolved) is None:
                continue
            if original_thread_url is None:
                original_thread_url = resolved
            source_links.append(
                SourceLinkCandidate(
                    "article",
                    1,
                    len(source_links) + 1,
                    resolved,
                    "thread_candidate",
                    text_content(anchor),
                )
            )

        article = ArticleObservation(
            "fc2:yarucha.blog.fc2.com",
            article_key,
            canonical_url,
            title,
            published_at,
            original_thread_url,
        )
        return ParsePage(
            "aggregator_article",
            "partial" if diagnostics else "succeeded",
            title=title,
            posts=tuple(posts),
            article=article,
            source_links=tuple(source_links),
            diagnostics=tuple(diagnostics),
        )

    @staticmethod
    def _article_key(url: str) -> str | None:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.hostname is None or parts.hostname.lower() != "yarucha.blog.fc2.com":
            return None
        match = _ARTICLE_PATH.fullmatch(parts.path)
        return None if match is None else match.group("key")


def _canonical_article_url(soup: BeautifulSoup, fallback: str) -> str:
    canonical = soup.find("link", attrs={"rel": "canonical"})
    canonical_href = canonical.get("href") if isinstance(canonical, Tag) else None
    if isinstance(canonical_href, str):
        resolved = resolved_http_url(fallback, canonical_href)
        if resolved is not None:
            return resolved
    open_graph = soup.find("meta", attrs={"property": "og:url"})
    open_graph_url = open_graph.get("content") if isinstance(open_graph, Tag) else None
    if isinstance(open_graph_url, str):
        resolved = resolved_http_url(fallback, open_graph_url)
        if resolved is not None:
            return resolved
    return fallback


def _published_at(soup: BeautifulSoup) -> str | None:
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    content = meta.get("content") if isinstance(meta, Tag) else None
    if isinstance(content, str):
        return content.strip() or None
    for selector in ("time[datetime]", ".entry_date", ".date", ".entry_time"):
        node = soup.select_one(selector)
        if isinstance(node, Tag):
            value = node.get("datetime")
            text = value if isinstance(value, str) else text_content(node).strip()
            if text:
                return text
    footer = soup.select_one(".bottom_navi")
    if isinstance(footer, Tag):
        match = _PUBLISHED.search(text_content(footer))
        if match is not None:
            return match.group(1)
    return None
