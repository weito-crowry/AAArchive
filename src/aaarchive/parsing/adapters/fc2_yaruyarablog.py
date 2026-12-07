"""やるやらブログ固有のFC2記事adapter。"""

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
from aaarchive.parsing.post import header_fields, is_deleted, post_references

_HOST = "yaruyarablog.blog.fc2.com"
_ARTICLE_PATH = re.compile(r"^/blog-entry-(?P<key>\d+)\.html$")
_CATEGORY_PATH = re.compile(r"^/blog-category-\d+\.html$")
_POST_HEADER = re.compile(
    r"^(?P<header>[ \t]*\d{1,9}[ \t]*名前[：:][^\r\n]*"
    r"(?:投稿日|投稿日時|投稿時間)[：:][^\r\n]*)[ \t]*$",
    re.MULTILINE,
)
_POST_DATE_LABEL = re.compile(r"(?:投稿日|投稿日時|投稿時間)\s*[：:]")
_EMPTY_MAIL_MARKER = re.compile(r"\[\s*\](?=\s*(?:投稿日|投稿日時|投稿時間)\s*[：:])")
_EPISODE_SUFFIX = re.compile(r"\s+第\d+話(?:\s|$)")


class FC2YaruyarablogAdapter:
    adapter_id = "fc2_yaruyarablog"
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
                        "The Yaruya FC2 adapter parses article pages only.",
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
                        "The URL is not a Yaruya FC2 article URL.",
                    ),
                ),
            )

        candidates: list[tuple[Tag, Tag, tuple[re.Match[str], ...]]] = []
        document_page_title = document_title(soup, prefer_open_graph=True)
        for entry in soup.select(".entry"):
            content_root = entry.select_one(".entry_text .aa")
            if not isinstance(content_root, Tag):
                continue
            body_text = text_content(content_root)
            headers = tuple(_POST_HEADER.finditer(body_text))
            if headers:
                candidates.append((entry, content_root, headers))

        title_matches = [
            candidate
            for candidate in candidates
            if (entry_title := _normalized_text(candidate[0].select_one(".entry_title")))
            and document_page_title is not None
            and entry_title in document_page_title
        ]
        if title_matches:
            candidates = title_matches

        if len(candidates) != 1:
            title = document_title(soup, prefer_open_graph=True)
            code = (
                "listed_post_boundaries_not_found" if not candidates else "article_body_ambiguous"
            )
            message = (
                "The article body did not contain recognized numbered post headers."
                if not candidates
                else "More than one entry contains numbered post headers."
            )
            return ParsePage(
                "aggregator_article",
                "failed",
                title=title,
                diagnostics=(Diagnostic(code, "error", message),),
            )

        entry, content_root, headers = candidates[0]
        title_node = entry.select_one(".entry_title")
        title = _normalized_text(title_node) if isinstance(title_node, Tag) else None
        diagnostics: list[Diagnostic] = []
        if title is None:
            diagnostics.append(
                Diagnostic(
                    "article_title_missing",
                    "warning",
                    "The Yaruya FC2 entry title was not found.",
                )
            )

        body_text = text_content(content_root)
        posts = _posts(soup, body_text, headers, page_url)
        article_url = _canonical_article_url(soup, page_url, article_key)
        source_links, original_thread_url = _source_links(entry, content_root, title, page_url)
        article = ArticleObservation(
            f"fc2:{_HOST}",
            article_key,
            article_url,
            title,
            _published_at(soup, entry),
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

    @staticmethod
    def _article_key(url: str) -> str | None:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.hostname is None or parts.hostname.lower() != _HOST:
            return None
        match = _ARTICLE_PATH.fullmatch(parts.path)
        return None if match is None else match.group("key")


def _posts(
    soup: BeautifulSoup,
    body_text: str,
    headers: tuple[re.Match[str], ...],
    page_url: str,
) -> tuple[PostObservation, ...]:
    posts: list[PostObservation] = []
    empty_header = soup.new_tag("dt")
    for index, match in enumerate(headers):
        header_raw = match.group("header")
        normalized_header = _EMPTY_MAIL_MARKER.sub("", header_raw)
        normalized_header = _POST_DATE_LABEL.sub(" ", normalized_header, count=1)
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
                    identity_resolver=thread_identity_from_url,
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


def _source_links(
    entry: Tag,
    content_root: Tag,
    title: str | None,
    page_url: str,
) -> tuple[tuple[SourceLinkCandidate, ...], str | None]:
    links: list[SourceLinkCandidate] = []
    original_thread_url: str | None = None
    work_title = _work_title(title)

    for selector in (".page_navi a[href]", ".relate_dl a[href]"):
        for anchor in entry.select(selector):
            label = _normalized_text(anchor)
            match_label = re.sub(r"^(?:<<|>>|←|→)\s*", "", label)
            href = anchor.get("href")
            if (
                work_title is None
                or not match_label.startswith(work_title)
                or not isinstance(href, str)
            ):
                continue
            resolved = resolved_http_url(page_url, href)
            if resolved is None or FC2YaruyarablogAdapter._article_key(resolved) is None:
                continue
            purpose = (
                "related_index_candidate"
                if "まとめ" in label or "目次" in label
                else "related_episode_candidate"
            )
            links.append(
                SourceLinkCandidate("article", 1, len(links) + 1, resolved, purpose, label)
            )

    if work_title is not None:
        for anchor in entry.select(".entry_navi a[href]"):
            label = _normalized_text(anchor)
            href = anchor.get("href")
            if not label.startswith(work_title) or not isinstance(href, str):
                continue
            resolved = resolved_http_url(page_url, href)
            if resolved is None or not _is_category_url(resolved):
                continue
            links.append(
                SourceLinkCandidate(
                    "article",
                    1,
                    len(links) + 1,
                    resolved,
                    "category_index_candidate",
                    label,
                )
            )

    for anchor in entry.select("a[href]"):
        if content_root in anchor.parents or _inside_link_group(anchor):
            continue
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
                _normalized_text(anchor),
            )
        )

    return tuple(links), original_thread_url


def _inside_link_group(anchor: Tag) -> bool:
    return any(
        isinstance(parent, Tag)
        and any(
            name in {"page_navi", "relate_dl", "entry_navi"} for name in (parent.get("class") or [])
        )
        for parent in anchor.parents
    )


def _work_title(title: str | None) -> str | None:
    if title is None:
        return None
    match = _EPISODE_SUFFIX.search(title)
    return None if match is None else title[: match.start()].strip()


def _is_category_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.hostname is not None
        and parts.hostname.lower() == _HOST
        and _CATEGORY_PATH.fullmatch(parts.path) is not None
    )


def _canonical_article_url(
    soup: BeautifulSoup,
    fallback: str,
    article_key: str,
) -> str:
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
        if resolved is not None and FC2YaruyarablogAdapter._article_key(resolved) == article_key:
            return resolved
    return fallback


def _published_at(soup: BeautifulSoup, entry: Tag) -> str | None:
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    value = meta.get("content") if isinstance(meta, Tag) else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    for selector in ("time[datetime]", ".entry_date", ".date", ".entry_time"):
        node = entry.select_one(selector)
        if not isinstance(node, Tag):
            continue
        value = node.get("datetime")
        result = value if isinstance(value, str) else text_content(node).strip()
        if result:
            return result
    return None


def _normalized_text(node: Tag | None) -> str:
    return " ".join(text_content(node).split()) if node is not None else ""
