"""やる夫たちのいる日常のFC2記事adapter。"""

import re
from dataclasses import replace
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
    ParseStatus,
    PostObservation,
    SourceLinkCandidate,
)
from aaarchive.parsing.post import line_post_headers, line_post_observations

_HOST = "yaruonichijou.com"
_ARTICLE_PATH = re.compile(r"^/blog-entry-(?P<key>\d+)\.html$")
_TIMESTAMP = re.compile(
    r"\d{4}[/-]\d{1,2}[/-]\d{1,2}(?:\([^)]{1,8}\))?"
    r"\s+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
)
_NUMBERED_POST_HEADER = re.compile(
    r"^[ \t]*(?P<header>\d{1,9}[ \t]*[：:][^\r\n]*?"
    r"\d{4}[/-]\d{1,2}[/-]\d{1,2}(?:\([^)]{1,8}\))?"
    r"\s+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?[^\r\n]*?"
    r"\bID\s*[：:]\s*[A-Za-z0-9?+./_-]+[^\r\n]*)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)


class FC2YaruonichijouAdapter:
    adapter_id = "fc2_yaruonichijou"
    revision = "1"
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
                    Diagnostic(
                        "page_kind_unsupported",
                        "error",
                        "The Yaruonichijou FC2 adapter parses article pages only.",
                    ),
                ),
            )

        page_url = context.final_url or context.requested_url or ""
        article_key = self._article_key(page_url)
        soup = parse_document(context.text)
        if article_key is None:
            return ParsePage(
                "aggregator_article",
                "failed",
                title=document_title(soup, prefer_open_graph=True),
                diagnostics=(
                    Diagnostic(
                        "article_identity_unresolved",
                        "error",
                        "The URL is not a Yaruonichijou article URL.",
                    ),
                ),
            )

        outline = soup.select_one(".ently_outline")
        content_root = outline.select_one(".ently_text") if isinstance(outline, Tag) else None
        title = _article_title(soup, outline)
        published_at = _published_at(soup, outline)
        canonical_url = _canonical_article_url(soup, page_url, article_key)
        article = ArticleObservation(
            f"fc2:{_HOST}",
            article_key,
            canonical_url,
            title,
            published_at,
            None,
        )
        diagnostics: list[Diagnostic] = []
        if title is None:
            diagnostics.append(
                Diagnostic(
                    "article_title_missing",
                    "warning",
                    "The Yaruonichijou article title was not found.",
                )
            )
        if not isinstance(content_root, Tag):
            diagnostics.append(
                Diagnostic(
                    "article_body_unavailable",
                    "error",
                    "The Yaruonichijou article text container was not found.",
                )
            )
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                article=article,
                diagnostics=tuple(diagnostics),
            )

        aa_blocks = content_root.select(".aa") or [content_root]
        parsed_posts: list[PostObservation] = []
        for block_ordinal, block in enumerate(aa_blocks, start=1):
            body_text = text_content(block)
            headers = _post_headers(body_text)
            block_posts = line_post_observations(
                soup,
                body_text,
                headers,
                page_url,
                identity_resolver=thread_identity_from_url,
            )
            for post in block_posts:
                parsed_posts.append(
                    replace(
                        post,
                        ordinal=len(parsed_posts) + 1,
                        datetime_raw=_full_timestamp(post.header_raw) or post.datetime_raw,
                        locator=f"aa:{block_ordinal}:{post.locator}",
                    )
                )
        posts = tuple(parsed_posts)
        for post in posts:
            if post.body_missing:
                diagnostics.append(
                    Diagnostic(
                        "listed_post_body_missing",
                        "warning",
                        "A Yaruonichijou post header has no following body text.",
                        post.locator,
                    )
                )

        source_links, original_thread_url = _source_links(
            outline if isinstance(outline, Tag) else content_root,
            content_root,
            page_url,
            article_key,
        )
        article = replace(article, original_thread_url=original_thread_url)
        if not posts:
            diagnostics.append(
                Diagnostic(
                    "listed_post_boundaries_not_found",
                    "warning" if source_links else "error",
                    "The article has no recognized numbered post headers.",
                )
            )
            status: ParseStatus = "partial" if source_links else "failed"
        else:
            status = "partial" if diagnostics else "succeeded"
        return ParsePage(
            "aggregator_article",
            status,
            title=title,
            posts=posts,
            article=article,
            source_links=source_links,
            diagnostics=tuple(diagnostics),
        )

    @staticmethod
    def _article_key(url: str) -> str | None:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.scheme.lower() not in {"http", "https"}:
            return None
        if parts.hostname is None or parts.hostname.lower() != _HOST:
            return None
        match = _ARTICLE_PATH.fullmatch(parts.path)
        return None if match is None else match.group("key")


def _post_headers(body_text: str) -> tuple[re.Match[str], ...]:
    headers = {(match.start(), match.end()): match for match in line_post_headers(body_text)}
    headers.update(
        {(match.start(), match.end()): match for match in _NUMBERED_POST_HEADER.finditer(body_text)}
    )
    return tuple(headers[key] for key in sorted(headers))


def _full_timestamp(header: str) -> str | None:
    match = _TIMESTAMP.search(header)
    return None if match is None else match.group(0).strip()


def _article_title(soup: BeautifulSoup, outline: Tag | None) -> str | None:
    title_node = outline.select_one(".ently_title") if isinstance(outline, Tag) else None
    if isinstance(title_node, Tag):
        title = " ".join(text_content(title_node).split())
        if title:
            return title
    return document_title(soup, prefer_open_graph=True)


def _canonical_article_url(soup: BeautifulSoup, fallback: str, article_key: str) -> str:
    for node in (
        soup.find("link", attrs={"rel": "canonical"}),
        soup.find("meta", attrs={"property": "og:url"}),
    ):
        if not isinstance(node, Tag):
            continue
        attribute = "href" if node.name == "link" else "content"
        value = node.get(attribute)
        if not isinstance(value, str):
            continue
        resolved = resolved_http_url(fallback, value)
        if resolved is not None and FC2YaruonichijouAdapter._article_key(resolved) == article_key:
            return resolved
    return fallback


def _published_at(soup: BeautifulSoup, outline: Tag | None) -> str | None:
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    value = meta.get("content") if isinstance(meta, Tag) else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(outline, Tag):
        for selector in ("time[datetime]", ".ently_date", ".ently_time", ".entry_date", ".date"):
            node = outline.select_one(selector)
            if not isinstance(node, Tag):
                continue
            date_value = node.get("datetime")
            result = date_value if isinstance(date_value, str) else text_content(node).strip()
            if result:
                return result
    return None


def _source_links(
    article_root: Tag,
    content_root: Tag,
    page_url: str,
    article_key: str,
) -> tuple[tuple[SourceLinkCandidate, ...], str | None]:
    links: list[SourceLinkCandidate] = []
    original_thread_url: str | None = None
    for anchor in content_root.select("a[href]"):
        href = anchor.get("href")
        resolved = resolved_http_url(page_url, href) if isinstance(href, str) else None
        if resolved is None:
            continue
        linked_key = FC2YaruonichijouAdapter._article_key(resolved)
        if linked_key is None or linked_key == article_key:
            continue
        links.append(
            SourceLinkCandidate(
                "article",
                1,
                len(links) + 1,
                resolved,
                "related_episode_candidate",
                " ".join(text_content(anchor).split()),
            )
        )

    for anchor in article_root.select("a[href]"):
        href = anchor.get("href")
        resolved = resolved_http_url(page_url, href) if isinstance(href, str) else None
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
