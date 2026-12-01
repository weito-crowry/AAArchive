"""利用者指定R401カテゴリ目次のadapter。"""

import re
from urllib.parse import urlsplit

from bs4 import Tag

from aaarchive.parsing.html import document_title, parse_document, resolved_http_url, text_content
from aaarchive.parsing.models import (
    AdapterContext,
    AggregateIndexEntry,
    Diagnostic,
    PageKind,
    ParsePage,
)

_INDEX_PATH = re.compile(r"^/yaruo/categories/\d+/?$")
_EPISODE = re.compile(r"\bEC\s*\d+\b|第\s*\d+\s*(?:話|回)|その\s*\d+", re.IGNORECASE)


class R401IndexAdapter:
    adapter_id = "r401"
    revision = "3"
    page_kinds: tuple[PageKind, ...] = ("aggregator_index",)

    def recognizes(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        return (
            parts.hostname is not None
            and parts.hostname.lower() == "rss.r401.net"
            and _INDEX_PATH.fullmatch(parts.path) is not None
        )

    def page_kind_for_url(self, url: str) -> PageKind | None:
        return "aggregator_index" if self.recognizes(url) else None

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
        if page_kind != "aggregator_index":
            return ParsePage(
                page_kind,
                "failed",
                diagnostics=(
                    Diagnostic("page_kind_unsupported", "error", "R401 parses category indexes."),
                ),
            )
        soup = parse_document(context.text)
        entries: list[AggregateIndexEntry] = []
        diagnostics: list[Diagnostic] = []
        for card in soup.find_all(class_="item"):
            classes = card.get("class")
            if isinstance(classes, list) and "item-cat" in classes:
                continue
            anchor = card.select_one(".item-name a[href]")
            if not isinstance(anchor, Tag):
                anchor = card.find("a", href=True)
            if not isinstance(anchor, Tag):
                diagnostics.append(
                    Diagnostic(
                        "index_item_link_missing",
                        "warning",
                        "A category item has no article link.",
                        f"item:{len(entries) + 1}",
                    )
                )
                continue
            href = anchor.get("href")
            resolved = resolved_http_url(context.final_url, href) if isinstance(href, str) else None
            if resolved is None:
                diagnostics.append(
                    Diagnostic(
                        "index_item_url_invalid",
                        "warning",
                        "A category item link could not be resolved to HTTP(S).",
                        f"item:{len(entries) + 1}",
                    )
                )
                continue
            display_text = text_content(anchor)
            title = anchor.get_text(" ", strip=True) or None
            date_node = card.select_one(".item-date")
            published_at = (
                None if not isinstance(date_node, Tag) else text_content(date_node).strip()
            )
            episode_match = _EPISODE.search(title or display_text)
            episode_hint = None if episode_match is None else episode_match.group(0)
            entries.append(
                AggregateIndexEntry(
                    len(entries) + 1,
                    resolved,
                    title,
                    display_text,
                    episode_hint,
                    published_at or None,
                )
            )
        if not entries:
            diagnostics.append(
                Diagnostic(
                    "index_entries_not_found",
                    "error",
                    "No R401 category items with article links were recognized.",
                )
            )
            return ParsePage(
                "aggregator_index",
                "failed",
                title=document_title(soup),
                diagnostics=tuple(diagnostics),
            )
        return ParsePage(
            "aggregator_index",
            "partial" if diagnostics else "succeeded",
            title=document_title(soup),
            index_entries=tuple(entries),
            diagnostics=tuple(diagnostics),
        )
