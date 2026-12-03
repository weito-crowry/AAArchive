"""やる夫BOOKのカテゴリ作品一覧と掲載レス記事を解析する。"""

import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup, Tag

from aaarchive.parsing.adapters.shitaraba import thread_identity_from_url
from aaarchive.parsing.html import document_title, parse_document, resolved_http_url, text_content
from aaarchive.parsing.models import (
    AdapterContext,
    AggregateIndexEntry,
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

_HOSTS = frozenset({"yaruobook.jp", "www.yaruobook.jp"})
_WORDPRESS_POST_CLASS = re.compile(r"^post-(\d+)$")
_WORDPRESS_BODY_CLASS = re.compile(r"^postid-(\d+)$")


class YaruobookAdapter:
    adapter_id = "yaruobook"
    revision = "1"
    page_kinds: tuple[PageKind, ...] = ("aggregator_index", "aggregator_article")

    def recognizes(self, url: str) -> bool:
        return self.page_kind_for_url(url) is not None

    def page_kind_for_url(self, url: str) -> PageKind | None:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.hostname is None or parts.hostname.lower() not in _HOSTS:
            return None
        query = parse_qs(parts.query)
        if _numeric_query_value(query, "p") is not None:
            return "aggregator_article"
        if _numeric_query_value(query, "cat") is not None:
            return "aggregator_index"
        return None

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
        if page_kind == "aggregator_index":
            return self._parse_index(context)
        if page_kind == "aggregator_article":
            return self._parse_article(context)
        return ParsePage(
            page_kind,
            "failed",
            diagnostics=(
                Diagnostic(
                    "page_kind_unsupported",
                    "error",
                    "Yaruobook parses WordPress category indexes and post articles.",
                ),
            ),
        )

    @staticmethod
    def _parse_index(context: AdapterContext) -> ParsePage:
        soup = parse_document(context.text)
        main = soup.select_one("#main")
        if not isinstance(main, Tag):
            return ParsePage(
                "aggregator_index",
                "failed",
                title=document_title(soup),
                diagnostics=(
                    Diagnostic(
                        "index_container_not_found",
                        "error",
                        "The Yaruobook main content container was not found.",
                    ),
                ),
            )

        heading = main.select_one("h1.archive-title")
        title = None if not isinstance(heading, Tag) else text_content(heading).strip() or None
        entries: list[AggregateIndexEntry] = []
        diagnostics: list[Diagnostic] = []
        page_url = context.final_url or context.requested_url

        for card in main.select("article.entry-card"):
            title_node = card.select_one(".entry-card-title")
            if not isinstance(title_node, Tag):
                diagnostics.append(
                    Diagnostic(
                        "index_item_title_missing",
                        "warning",
                        "A Yaruobook category card has no article title.",
                        f"item:{len(entries) + 1}",
                    )
                )
                continue
            anchor = card.find_parent("a", href=True)
            if not isinstance(anchor, Tag):
                diagnostics.append(
                    Diagnostic(
                        "index_item_link_missing",
                        "warning",
                        "A Yaruobook category card has no enclosing article link.",
                        f"item:{len(entries) + 1}",
                    )
                )
                continue
            href = anchor.get("href")
            resolved = resolved_http_url(page_url, href) if isinstance(href, str) else None
            if resolved is None:
                diagnostics.append(
                    Diagnostic(
                        "index_item_url_invalid",
                        "warning",
                        "A Yaruobook category card URL could not be resolved to HTTP(S).",
                        f"item:{len(entries) + 1}",
                    )
                )
                continue
            date_node = card.select_one("time[datetime], time, .post-date")
            published_at = (
                None if not isinstance(date_node, Tag) else text_content(date_node).strip() or None
            )
            entries.append(
                AggregateIndexEntry(
                    len(entries) + 1,
                    resolved,
                    title_node.get_text(" ", strip=True) or None,
                    text_content(anchor),
                    None,
                    published_at,
                )
            )

        if not entries:
            diagnostics.append(
                Diagnostic(
                    "index_entries_not_found",
                    "error",
                    "No Yaruobook category cards with article links were recognized.",
                )
            )
            return ParsePage(
                "aggregator_index",
                "failed",
                title=title or document_title(soup),
                diagnostics=tuple(diagnostics),
            )
        return ParsePage(
            "aggregator_index",
            "partial" if diagnostics else "succeeded",
            title=title or document_title(soup),
            index_entries=tuple(entries),
            diagnostics=tuple(diagnostics),
        )

    @staticmethod
    def _parse_article(context: AdapterContext) -> ParsePage:
        soup = parse_document(context.text)
        main = soup.select_one("#main")
        article_root = None
        if isinstance(main, Tag):
            article_root = next(
                (
                    article
                    for article in main.select("article")
                    if isinstance(article.select_one("h1.entry-title"), Tag)
                    and isinstance(article.select_one(".entry-content"), Tag)
                ),
                None,
            )
        if article_root is None:
            return ParsePage(
                "aggregator_article",
                "failed",
                title=document_title(soup),
                diagnostics=(
                    Diagnostic(
                        "article_container_not_found",
                        "error",
                        "The Yaruobook article content container was not found.",
                    ),
                ),
            )

        canonical_url = _canonical_url(soup, context)
        article_key = _article_key(soup, article_root, canonical_url, context)
        title_node = article_root.select_one("h1.entry-title")
        title = (
            None if not isinstance(title_node, Tag) else text_content(title_node).strip() or None
        )
        diagnostics: list[Diagnostic] = []
        if article_key is None:
            diagnostics.append(
                Diagnostic(
                    "article_identity_unresolved",
                    "error",
                    "A numeric WordPress post identity was not found in the URL or article markup.",
                )
            )
        if title is None:
            diagnostics.append(
                Diagnostic(
                    "article_title_missing",
                    "warning",
                    "The Yaruobook article title was not found.",
                )
            )

        content_root = article_root.select_one(".entry-content")
        posts: list[PostObservation] = []
        if isinstance(content_root, Tag):
            for ordinal, header in enumerate(content_root.select("dl > dt.author-res-dt"), start=1):
                body_node = following_dd(header)
                if body_node is not None:
                    classes = body_node.get("class")
                    if not isinstance(classes, list) or "author-res" not in classes:
                        body_node = None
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
                            "A Yaruobook listed post header has no following author-res body.",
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
                            body_node, body, context.final_url or context.requested_url
                        ),
                        body_node is None,
                    )
                )

        if not posts:
            diagnostics.append(
                Diagnostic(
                    "listed_post_boundaries_not_found",
                    "error",
                    "The Yaruobook article has no recognized author-res post boundaries.",
                )
            )
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title or document_title(soup),
                diagnostics=tuple(diagnostics),
            )
        if article_key is None:
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                posts=tuple(posts),
                diagnostics=tuple(diagnostics),
            )

        source_links, original_thread_url = _article_source_links(
            article_root, context.final_url or context.requested_url
        )
        article = ArticleObservation(
            "yaruobook:yaruobook.jp",
            article_key,
            canonical_url,
            title,
            _published_at(article_root),
            original_thread_url,
        )
        return ParsePage(
            "aggregator_article",
            "partial" if diagnostics else "succeeded",
            title=title,
            posts=tuple(posts),
            article=article,
            source_links=source_links,
            diagnostics=tuple(diagnostics),
        )


def _numeric_query_value(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key, [])
    if len(values) != 1 or not values[0].isdecimal():
        return None
    return values[0]


def _canonical_url(soup: BeautifulSoup, context: AdapterContext) -> str:
    fallback = context.final_url or context.requested_url or ""
    canonical = soup.find("link", attrs={"rel": "canonical"})
    href = canonical.get("href") if isinstance(canonical, Tag) else None
    resolved = resolved_http_url(fallback, href) if isinstance(href, str) else None
    if resolved is None:
        return fallback
    try:
        host = urlsplit(resolved).hostname
    except ValueError:
        return fallback
    return resolved if host is not None and host.lower() in _HOSTS else fallback


def _article_key(
    soup: BeautifulSoup,
    article_root: Tag,
    canonical_url: str,
    context: AdapterContext,
) -> str | None:
    for url in (canonical_url, context.final_url, context.requested_url):
        if url is None:
            continue
        try:
            query = parse_qs(urlsplit(url).query)
        except ValueError:
            continue
        value = _numeric_query_value(query, "p")
        if value is not None:
            return value
    for classes, pattern in (
        (article_root.get("class"), _WORDPRESS_POST_CLASS),
        (soup.body.get("class") if isinstance(soup.body, Tag) else None, _WORDPRESS_BODY_CLASS),
    ):
        if isinstance(classes, list):
            for value in classes:
                match = pattern.fullmatch(str(value))
                if match is not None:
                    return match.group(1)
    return None


def _published_at(article: Tag) -> str | None:
    node = article.select_one("time[datetime]")
    if isinstance(node, Tag):
        value = node.get("datetime")
        if isinstance(value, str) and value.strip():
            return value.strip()
    node = article.select_one("time, .entry-date")
    return None if not isinstance(node, Tag) else text_content(node).strip() or None


def _article_source_links(
    article: Tag, page_url: str | None
) -> tuple[tuple[SourceLinkCandidate, ...], str | None]:
    links: list[SourceLinkCandidate] = []
    original_thread_url: str | None = None
    for anchor in article.select("a[href]"):
        href = anchor.get("href")
        resolved = resolved_http_url(page_url, href) if isinstance(href, str) else None
        if resolved is None:
            continue
        purpose: str | None = None
        if anchor.find_parent("div", class_="entry-categories") is not None:
            purpose = "category_index_candidate"
        else:
            purpose = _related_purpose(anchor, article)
            if purpose is None and anchor.find_parent("dd", class_="author-res") is None:
                if thread_identity_from_url(resolved) is not None:
                    purpose = "thread_candidate"
                    if original_thread_url is None:
                        original_thread_url = resolved
        if purpose is not None:
            links.append(
                SourceLinkCandidate(
                    "article",
                    1,
                    len(links) + 1,
                    resolved,
                    purpose,
                    text_content(anchor),
                )
            )
    return tuple(links), original_thread_url


def _related_purpose(anchor: Tag, article: Tag) -> str | None:
    current = anchor.parent
    while isinstance(current, Tag) and current is not article:
        values = current.get("class")
        if isinstance(values, list):
            related_classes = tuple(
                str(value).lower()
                for value in values
                if str(value).lower().startswith("relatedposts")
            )
            if any("next" in value for value in related_classes):
                return "next_episode_candidate"
            if any("prev" in value or "previous" in value for value in related_classes):
                return "previous_episode_candidate"
            if related_classes:
                return "related_episode_candidate"
        current = current.parent
    return None
