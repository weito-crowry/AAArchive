"""利用可能adapterの登録、一覧、URLからの選択。"""

from aaarchive.errors import InputValidationError
from aaarchive.parsing.adapters.base import SiteAdapter
from aaarchive.parsing.adapters.fc2 import FC2ArticleAdapter
from aaarchive.parsing.adapters.fc2_yaruonichijou import FC2YaruonichijouAdapter
from aaarchive.parsing.adapters.fc2_yaruyarablog import FC2YaruyarablogAdapter
from aaarchive.parsing.adapters.r401 import R401IndexAdapter
from aaarchive.parsing.adapters.shaberup_wizdom import ShaberupWizdomAdapter
from aaarchive.parsing.adapters.shitaraba import ShitarabaAdapter
from aaarchive.parsing.adapters.wordpress_yaruyarablog import WordPressYaruyarablogAdapter
from aaarchive.parsing.adapters.yarufox import YarufoxAdapter
from aaarchive.parsing.adapters.yaruobook import YaruobookAdapter
from aaarchive.parsing.models import AdapterInfo, Diagnostic, PageKind


class AdapterSelection:
    def __init__(
        self,
        adapter: SiteAdapter | None,
        page_kind: PageKind,
        diagnostics: tuple[Diagnostic, ...] = (),
    ) -> None:
        self.adapter = adapter
        self.page_kind = page_kind
        self.diagnostics = diagnostics


class AdapterRegistry:
    def __init__(self, adapters: tuple[SiteAdapter, ...]) -> None:
        ids = [adapter.adapter_id for adapter in adapters]
        if len(ids) != len(set(ids)):
            raise ValueError("adapter ids must be unique")
        self._adapters = adapters

    def list_adapters(self) -> tuple[AdapterInfo, ...]:
        return tuple(
            AdapterInfo(adapter.adapter_id, adapter.revision, adapter.page_kinds)
            for adapter in self._adapters
        )

    def by_id(self, adapter_id: str) -> SiteAdapter | None:
        return next(
            (adapter for adapter in self._adapters if adapter.adapter_id == adapter_id), None
        )

    def select(
        self,
        url: str | None,
        *,
        adapter_id: str | None = None,
        page_kind: PageKind | None = None,
    ) -> AdapterSelection:
        if adapter_id is not None:
            adapter = self.by_id(adapter_id)
            if adapter is None:
                raise InputValidationError(f"unknown adapter id: {adapter_id}")
            kind = page_kind or (None if url is None else adapter.page_kind_for_url(url))
            if kind is None:
                return AdapterSelection(
                    adapter,
                    "unknown",
                    (
                        Diagnostic(
                            "page_kind_unresolved",
                            "warning",
                            "Specify a supported page kind for this adapter and URL.",
                        ),
                    ),
                )
            return AdapterSelection(adapter, kind)

        candidates = tuple(
            adapter for adapter in self._adapters if url is not None and adapter.recognizes(url)
        )
        if len(candidates) == 1:
            adapter = candidates[0]
            kind = page_kind or adapter.page_kind_for_url(url or "")
            if kind is not None:
                return AdapterSelection(adapter, kind)
        if len(candidates) > 1:
            return AdapterSelection(
                None,
                page_kind or "unknown",
                (
                    Diagnostic(
                        "adapter_ambiguous",
                        "warning",
                        "More than one adapter recognizes this URL; specify an adapter id.",
                    ),
                ),
            )
        return AdapterSelection(
            None,
            page_kind or "unknown",
            (
                Diagnostic(
                    "adapter_unsupported",
                    "warning",
                    "No registered adapter recognizes this URL.",
                ),
            ),
        )


def default_adapter_registry() -> AdapterRegistry:
    return AdapterRegistry(
        (
            ShitarabaAdapter(),
            ShaberupWizdomAdapter(),
            R401IndexAdapter(),
            FC2ArticleAdapter(),
            FC2YaruyarablogAdapter(),
            FC2YaruonichijouAdapter(),
            WordPressYaruyarablogAdapter(),
            YaruobookAdapter(),
            YarufoxAdapter(),
        )
    )
