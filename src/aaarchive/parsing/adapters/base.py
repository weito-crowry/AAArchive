"""adapter実装の共通protocol。"""

from typing import Protocol

from aaarchive.parsing.models import AdapterContext, PageKind, ParsePage


class SiteAdapter(Protocol):
    adapter_id: str
    revision: str
    page_kinds: tuple[PageKind, ...]

    def recognizes(self, url: str) -> bool: ...

    def page_kind_for_url(self, url: str) -> PageKind | None: ...

    def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage: ...
