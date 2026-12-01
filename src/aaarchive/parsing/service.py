"""保存済みI1 fetchを純粋なadapterで解析し、観測結果を保存する。"""

import hashlib
import json
from dataclasses import replace

from aaarchive.errors import ArtifactIntegrityError, HTMLDecodeError, WorkspaceError
from aaarchive.links import decode_html_detailed
from aaarchive.models import FetchRecord
from aaarchive.parsing.models import (
    AdapterContext,
    Diagnostic,
    PageKind,
    ParsePage,
    ParseRunResult,
)
from aaarchive.parsing.registry import AdapterRegistry, default_adapter_registry
from aaarchive.parsing.repository import ParseRepository
from aaarchive.raw_store import RawStore
from aaarchive.workspace import Workspace

_DECODER_REVISION = "1"


class ParseService:
    def __init__(self, workspace: Workspace, registry: AdapterRegistry | None = None) -> None:
        self.workspace = workspace
        self.registry = registry or default_adapter_registry()
        self.repository = ParseRepository(workspace)
        self.raw_store = RawStore(workspace.root)

    def parse_fetch(
        self,
        fetch_id: int,
        *,
        page_kind: PageKind | None = None,
        adapter_id: str | None = None,
        encoding: str | None = None,
        refresh: bool = False,
    ) -> ParseRunResult:
        fetch = self.workspace.get_fetch(fetch_id)
        if fetch is None:
            raise WorkspaceError("fetch record was not found")
        if fetch.status != "succeeded" or fetch.artifact_sha256 is None:
            raise WorkspaceError("fetch record has no successful raw artifact")
        artifact = self.workspace.get_artifact(fetch.artifact_sha256)
        if artifact is None or artifact.size_bytes != fetch.artifact_size_bytes:
            raise ArtifactIntegrityError("raw artifact metadata is missing or inconsistent")
        if artifact.relative_path != f"raw/{artifact.sha256}.bin":
            raise ArtifactIntegrityError("raw artifact reference is not workspace-relative")
        content = self.raw_store.read(artifact.sha256)
        if len(content) != artifact.size_bytes:
            raise ArtifactIntegrityError("raw artifact size does not match its database record")

        selected = self.registry.select(
            fetch.final_url or fetch.requested_url,
            adapter_id=adapter_id,
            page_kind=page_kind,
        )
        adapter = selected.adapter
        selected_kind = selected.page_kind
        stored_adapter_id = "unsupported" if adapter is None else adapter.adapter_id
        stored_revision = "0" if adapter is None else adapter.revision

        if adapter is None or selected_kind == "unknown":
            page = ParsePage(
                selected_kind,
                "unsupported",
                diagnostics=selected.diagnostics
                or (Diagnostic("adapter_unsupported", "warning", "No adapter was selected."),),
            )
            return self._save_result(
                fetch,
                artifact.sha256,
                stored_adapter_id,
                stored_revision,
                page,
                "unknown",
                "unresolved",
                encoding,
                fetch.charset_hint,
                refresh,
            )

        try:
            decoded = decode_html_detailed(
                content,
                charset_hint=fetch.charset_hint,
                encoding_override=encoding,
            )
        except HTMLDecodeError:
            page = ParsePage(
                selected_kind,
                "failed",
                diagnostics=(
                    Diagnostic(
                        "html_decode_failed",
                        "error",
                        "The saved HTML could not be decoded without data loss.",
                    ),
                ),
            )
            return self._save_result(
                fetch,
                artifact.sha256,
                stored_adapter_id,
                stored_revision,
                page,
                "unknown",
                "unresolved",
                encoding,
                fetch.charset_hint,
                refresh,
            )

        context = AdapterContext(
            fetch.requested_url,
            fetch.final_url,
            decoded.text,
            decoded.encoding,
            decoded.source,
        )
        page = adapter.parse(context, selected_kind)
        if decoded.warnings:
            decode_diagnostics = tuple(
                Diagnostic(warning, "warning", f"HTML decoder reported {warning}.")
                for warning in decoded.warnings
            )
            status = "partial" if page.status == "succeeded" else page.status
            page = replace(
                page,
                status=status,
                diagnostics=decode_diagnostics + page.diagnostics,
            )
        return self._save_result(
            fetch,
            artifact.sha256,
            stored_adapter_id,
            stored_revision,
            page,
            decoded.encoding,
            decoded.source,
            encoding,
            fetch.charset_hint,
            refresh,
            decode_warnings=decoded.warnings,
        )

    def _save_result(
        self,
        fetch: FetchRecord,
        artifact_sha256: str,
        adapter_id: str,
        adapter_revision: str,
        page: ParsePage,
        encoding: str,
        encoding_source: str,
        encoding_override: str | None,
        charset_hint: str | None,
        refresh: bool,
        *,
        decode_warnings: tuple[str, ...] = (),
    ) -> ParseRunResult:
        fetch_id = fetch.id
        requested_url = fetch.requested_url
        final_url = fetch.final_url
        fingerprint = _input_fingerprint(
            fetch_id=fetch_id,
            artifact_sha256=artifact_sha256,
            requested_url=requested_url,
            final_url=final_url,
            adapter_id=adapter_id,
            adapter_revision=adapter_revision,
            page_kind=page.page_kind,
            encoding=encoding,
            encoding_source=encoding_source,
            encoding_override=encoding_override,
            charset_hint=charset_hint,
            decode_warnings=decode_warnings,
        )
        if not refresh and page.status == "succeeded":
            reusable = self.repository.find_reusable(fingerprint)
            if reusable is not None:
                return ParseRunResult(reusable, None, True)
        record = self.repository.save(
            fetch_id=fetch_id,
            artifact_sha256=artifact_sha256,
            requested_url=requested_url,
            final_url=final_url,
            adapter_id=adapter_id,
            adapter_revision=adapter_revision,
            page=page,
            encoding=encoding,
            encoding_source=encoding_source,
            input_fingerprint=fingerprint,
        )
        return ParseRunResult(record, page, False)


def _input_fingerprint(
    *,
    fetch_id: int,
    artifact_sha256: str,
    requested_url: str | None,
    final_url: str | None,
    adapter_id: str,
    adapter_revision: str,
    page_kind: PageKind,
    encoding: str,
    encoding_source: str,
    encoding_override: str | None,
    charset_hint: str | None,
    decode_warnings: tuple[str, ...],
) -> str:
    payload = {
        "fetch_id": fetch_id,
        "artifact_sha256": artifact_sha256,
        "requested_url": requested_url,
        "final_url": final_url,
        "adapter_id": adapter_id,
        "adapter_revision": adapter_revision,
        "page_kind": page_kind,
        "encoding": encoding,
        "encoding_source": encoding_source,
        "encoding_override": encoding_override,
        "charset_hint": charset_hint,
        "decode_warnings": decode_warnings,
        "decoder_revision": _DECODER_REVISION,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()
