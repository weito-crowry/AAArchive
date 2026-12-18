"""保存済みHTMLの文字コード判定、リンク抽出、フィルタ。"""

import codecs
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag
from charset_normalizer import from_bytes

from aaarchive.errors import (
    ArtifactIntegrityError,
    HTMLDecodeError,
    InputValidationError,
    WorkspaceError,
)
from aaarchive.raw_store import RawStore
from aaarchive.urls import normalize_http_url
from aaarchive.workspace import Workspace

MAX_LINK_LIMIT = 200
_META_CHARSET = re.compile(rb"<meta\b[^>]*\bcharset\s*=\s*[\"']?\s*([-\w.]+)", re.IGNORECASE)
_META_CONTENT_CHARSET = re.compile(
    rb"<meta\b[^>]*\bcontent\s*=\s*[\"'][^\"']*charset\s*=\s*([-\w.]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LinkCandidate:
    position: int
    href: str
    text: str
    url: str | None
    reason: str | None

    @property
    def fetchable(self) -> bool:
        return self.url is not None and self.reason is None


@dataclass(frozen=True)
class LinkExtraction:
    page_url: str | None
    base_url: str | None
    encoding: str
    warnings: tuple[str, ...]
    links: tuple[LinkCandidate, ...]


@dataclass(frozen=True)
class LinkFilter:
    include_url: tuple[str, ...] = ()
    exclude_url: tuple[str, ...] = ()
    include_text: tuple[str, ...] = ()
    exclude_text: tuple[str, ...] = ()
    same_host: bool = False
    limit: int = MAX_LINK_LIMIT

    def __post_init__(self) -> None:
        if self.limit < 1 or self.limit > MAX_LINK_LIMIT:
            raise InputValidationError(f"link limit must be between 1 and {MAX_LINK_LIMIT}")
        for name in ("include_url", "exclude_url", "include_text", "exclude_text"):
            for pattern in getattr(self, name):
                try:
                    re.compile(pattern)
                except re.error as error:
                    raise InputValidationError(f"invalid {name} regex: {error.msg}") from error


@dataclass(frozen=True)
class LinkSelection:
    links: tuple[LinkCandidate, ...]
    matching_count: int
    unique_count: int
    duplicate_count: int
    truncated_count: int


@dataclass(frozen=True)
class LinkQueryResult:
    fetch_id: int
    page_url: str | None
    base_url: str | None
    encoding: str
    warnings: tuple[str, ...]
    links: tuple[LinkCandidate, ...]
    matching_count: int
    unique_count: int
    duplicate_count: int
    truncated_count: int


@dataclass(frozen=True)
class HTMLDecodeResult:
    text: str
    encoding: str
    source: str
    warnings: tuple[str, ...]


def parse_html_links(
    content: bytes,
    *,
    charset_hint: str | None = None,
    base_url: str | None = None,
) -> LinkExtraction:
    """保存済みHTMLからa[href]を出現順に抽出し、HTTP URL候補を解決する。"""
    page_url = None if base_url is None else normalize_http_url(base_url)
    text, encoding, decode_warnings = decode_html(content, charset_hint=charset_hint)
    soup = BeautifulSoup(text, "html.parser")
    effective_base, base_warnings = _effective_base(soup, page_url)
    links: list[LinkCandidate] = []
    for position, anchor in enumerate(soup.find_all("a", href=True), start=1):
        href_value = anchor.get("href")
        if not isinstance(href_value, str):
            continue
        href = href_value
        anchor_text = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
        resolved_url, reason = _resolve_href(href, effective_base)
        links.append(LinkCandidate(position, href, anchor_text, resolved_url, reason))
    return LinkExtraction(
        page_url,
        effective_base,
        encoding,
        tuple(decode_warnings + base_warnings),
        tuple(links),
    )


def decode_html(content: bytes, *, charset_hint: str | None = None) -> tuple[str, str, list[str]]:
    """HTTP/header/meta/BOMと検出結果を使い、文字を黙って捨てずに復号する。"""
    result = decode_html_detailed(content, charset_hint=charset_hint)
    return result.text, result.encoding, list(result.warnings)


def decode_html_detailed(
    content: bytes,
    *,
    charset_hint: str | None = None,
    encoding_override: str | None = None,
) -> HTMLDecodeResult:
    """I1のstrict decoderを共有し、採用encodingの根拠も返す。"""
    candidates: list[tuple[str, str]] = []
    warnings: list[str] = []
    bom = _bom_encoding(content)
    if bom is not None:
        candidates.append((bom, "bom"))
    if encoding_override:
        candidates.append((encoding_override.strip().strip("\"'"), "override"))
    if charset_hint:
        candidates.append((charset_hint.strip().strip("\"'"), "http"))
    meta_charset = _meta_charset(content[:8192])
    if meta_charset:
        candidates.append((meta_charset, "meta"))

    declared_encodings: set[str] = set()
    for label, _ in candidates:
        try:
            declared_encodings.add(codecs.lookup(label).name)
        except LookupError:
            pass
    if len(declared_encodings) > 1:
        warnings.append("charset_declaration_conflict")

    seen: set[str] = set()
    for label, source in candidates:
        try:
            canonical = codecs.lookup(label).name
        except LookupError:
            warnings.append(f"invalid_{source}_charset")
            continue
        if canonical in seen:
            continue
        codecs_to_try = (canonical, "cp932") if canonical == "shift_jis" else (canonical,)
        for candidate in codecs_to_try:
            if candidate in seen:
                continue
            seen.add(candidate)
            try:
                text = content.decode(candidate, errors="strict")
            except LookupError, UnicodeDecodeError:
                continue
            return HTMLDecodeResult(text, candidate, source, tuple(warnings))
        warnings.append(f"{source}_charset_decode_failed")

    try:
        return HTMLDecodeResult(
            content.decode("utf-8", errors="strict"), "utf-8", "utf-8", tuple(warnings)
        )
    except UnicodeDecodeError:
        pass
    try:
        match = from_bytes(content).best()
    except OSError, ValueError:
        match = None
    if match is not None:
        try:
            detected_encoding = codecs.lookup(match.encoding).name
            return HTMLDecodeResult(
                content.decode(detected_encoding, errors="strict"),
                detected_encoding,
                "detected",
                tuple(warnings),
            )
        except LookupError, UnicodeDecodeError:
            warnings.append("detected_charset_decode_failed")
    raise HTMLDecodeError("HTML bytes could not be decoded without data loss")


def apply_link_filters(
    links: tuple[LinkCandidate, ...],
    filters: LinkFilter,
    *,
    base_url: str | None,
    deduplicate: bool = False,
) -> LinkSelection:
    """正規表現・same-hostを適用し、必要時にURLを重複排除する。"""
    host = _host(base_url)
    if filters.same_host and host is None:
        raise InputValidationError("same-host filtering requires a page URL")
    include_url = _compile_many(filters.include_url)
    exclude_url = _compile_many(filters.exclude_url)
    include_text = _compile_many(filters.include_text)
    exclude_text = _compile_many(filters.exclude_text)
    matched: list[LinkCandidate] = []
    selected_candidates: list[LinkCandidate] = []
    seen: set[str] = set()
    duplicate_count = 0
    for link in links:
        search_url = link.url if link.url is not None else link.href
        if include_url and not any(pattern.search(search_url) for pattern in include_url):
            continue
        if any(pattern.search(search_url) for pattern in exclude_url):
            continue
        if include_text and not any(pattern.search(link.text) for pattern in include_text):
            continue
        if any(pattern.search(link.text) for pattern in exclude_text):
            continue
        if filters.same_host and (link.url is None or _host(link.url) != host):
            continue
        matched.append(link)
        if link.url is None:
            if not deduplicate:
                selected_candidates.append(link)
            continue
        if link.url in seen:
            duplicate_count += 1
            if deduplicate:
                continue
        else:
            seen.add(link.url)
        selected_candidates.append(link)

    selected = selected_candidates[: filters.limit]
    unique_count = len(seen)
    limit_count = unique_count if deduplicate else len(matched)
    return LinkSelection(
        tuple(selected),
        len(matched),
        unique_count,
        duplicate_count,
        max(0, limit_count - len(selected)),
    )


class LinkService:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.raw_store = RawStore(workspace.root)

    def extract(self, fetch_id: int) -> LinkExtraction:
        record = self.workspace.get_fetch(fetch_id)
        if record is None:
            raise WorkspaceError("fetch record was not found")
        if record.status != "succeeded" or record.artifact_sha256 is None:
            raise WorkspaceError("fetch record has no successful raw artifact")
        artifact = self.workspace.get_artifact(record.artifact_sha256)
        if artifact is None or artifact.size_bytes != record.artifact_size_bytes:
            raise ArtifactIntegrityError("raw artifact metadata is missing or inconsistent")
        if artifact.relative_path != f"raw/{artifact.sha256}.bin":
            raise ArtifactIntegrityError("raw artifact reference is not workspace-relative")
        content = self.raw_store.read(artifact.sha256)
        if len(content) != artifact.size_bytes:
            raise ArtifactIntegrityError("raw artifact size does not match its database record")
        return parse_html_links(
            content,
            charset_hint=record.charset_hint,
            base_url=record.final_url,
        )

    def query(self, fetch_id: int, filters: LinkFilter | None = None) -> LinkQueryResult:
        extraction = self.extract(fetch_id)
        selection = apply_link_filters(
            extraction.links,
            filters or LinkFilter(),
            base_url=extraction.page_url or extraction.base_url,
        )
        return LinkQueryResult(
            fetch_id,
            extraction.page_url,
            extraction.base_url,
            extraction.encoding,
            extraction.warnings,
            selection.links,
            selection.matching_count,
            selection.unique_count,
            selection.duplicate_count,
            selection.truncated_count,
        )


def _effective_base(soup: BeautifulSoup, page_url: str | None) -> tuple[str | None, list[str]]:
    base_url = page_url
    warnings: list[str] = []
    base_tag = soup.find("base", href=True)
    if not isinstance(base_tag, Tag):
        return base_url, warnings
    href = base_tag.get("href")
    if not isinstance(href, str):
        return base_url, ["invalid_base_href"]
    try:
        parts = urlsplit(href.strip())
    except ValueError:
        return None, ["invalid_base_href"]
    if page_url is None and not parts.scheme:
        return None, ["unresolved_base_href"]
    try:
        base_url = normalize_http_url(urljoin(page_url or "", href))
    except InputValidationError:
        warnings.append("invalid_base_href")
    return base_url, warnings


def _resolve_href(href: str, base_url: str | None) -> tuple[str | None, str | None]:
    cleaned = href.strip()
    if cleaned.startswith("#"):
        return None, "fragment_only"
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return None, "invalid_url"
    if parts.scheme and parts.scheme.lower() not in {"http", "https"}:
        return None, "unsupported_scheme"
    if not parts.scheme and base_url is None:
        return None, "relative_url_without_base"
    try:
        return normalize_http_url(urljoin(base_url or "", cleaned)), None
    except InputValidationError:
        return None, "invalid_url"


def _bom_encoding(content: bytes) -> str | None:
    if content.startswith(codecs.BOM_UTF32_LE) or content.startswith(codecs.BOM_UTF32_BE):
        return "utf-32"
    if content.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if content.startswith(codecs.BOM_UTF16_LE) or content.startswith(codecs.BOM_UTF16_BE):
        return "utf-16"
    return None


def _meta_charset(sample: bytes) -> str | None:
    match = _META_CHARSET.search(sample) or _META_CONTENT_CHARSET.search(sample)
    return None if match is None else match.group(1).decode("ascii", errors="strict")


def _compile_many(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern) for pattern in patterns)


def _host(url: str | None) -> str | None:
    if url is None:
        return None
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None
