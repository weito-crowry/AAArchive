"""各adapterが共有する、情報を圧縮しないHTMLテキスト補助。"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from bs4.element import Comment, NavigableString, PageElement

from aaarchive.errors import InputValidationError
from aaarchive.urls import normalize_http_url


def parse_document(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "html.parser")


def text_content(node: PageElement) -> str:
    """entityを復元し、brだけを改行へ変換して他の空白を保持する。"""
    parts: list[str] = []

    def append(current: PageElement) -> None:
        if isinstance(current, Comment):
            return
        if isinstance(current, NavigableString):
            parts.append(str(current))
        elif isinstance(current, Tag):
            if current.name in {"script", "style", "noscript"}:
                return
            if current.name == "br":
                parts.append("\n")
                return
            for child in current.children:
                append(child)

    append(node)
    return "".join(parts)


def resolved_http_url(base_url: str | None, href: str) -> str | None:
    try:
        if not href.strip():
            return None
        return normalize_http_url(urljoin(base_url or "", href))
    except InputValidationError, ValueError:
        return None


def document_title(soup: BeautifulSoup, *, prefer_open_graph: bool = False) -> str | None:
    if prefer_open_graph:
        meta = soup.find("meta", attrs={"property": "og:title"})
        content = meta.get("content") if isinstance(meta, Tag) else None
        if isinstance(content, str):
            title = content.strip()
            if title:
                return title
    title_tag = soup.find("title")
    if isinstance(title_tag, Tag):
        title = title_tag.get_text(" ", strip=True)
        if title:
            return title
    for tag_name in ("h1", "h2", "h3"):
        heading = soup.find(tag_name)
        if isinstance(heading, Tag):
            title = heading.get_text(" ", strip=True)
            if title:
                return title
    return None
