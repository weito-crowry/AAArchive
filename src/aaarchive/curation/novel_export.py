"""I5 curation read models for novel-writing exports."""

import hashlib
import json
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from aaarchive.curation.editor import _curation_row
from aaarchive.curation.ordering import CURATION_EPISODE_ORDER_BY, CURATION_ITEM_ORDER_BY
from aaarchive.curation.projection import CurationProjection
from aaarchive.database import ensure_supported_schema
from aaarchive.errors import InputValidationError, WorkspaceError
from aaarchive.workspace import Workspace

NOVEL_EXPORT_FORMAT = "aaarchive.novel-export"
NOVEL_EXPORT_SCHEMA_VERSION = 1
MAX_NOVEL_RESPONSE_BYTES = 60 * 1024


def _empty_export_counts() -> dict[str, int]:
    return {
        "total_items": 0,
        "included": 0,
        "exported_included": 0,
        "excluded": 0,
        "pending": 0,
        "held": 0,
        "stale": 0,
        "unknown_order": 0,
    }


def _encode_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class NovelExportService:
    """Build episode-separated, provenance-rich documents from a pinned revision."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.projection = CurationProjection(workspace)

    def export(
        self,
        curation_run_id: int,
        *,
        expected_revision: int,
        output_dir: Path,
        episode_id: int | None = None,
    ) -> dict[str, object]:
        if (
            not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or expected_revision < 0
        ):
            raise InputValidationError("expected_revision must be a non-negative integer")
        if episode_id is not None and (
            not isinstance(episode_id, int) or isinstance(episode_id, bool) or episode_id <= 0
        ):
            raise InputValidationError("episode_id must be a positive integer")
        target = output_dir.expanduser().resolve()
        if target.exists():
            raise InputValidationError("output directory already exists")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.tmp-", dir=target.parent))
        except OSError as error:
            raise WorkspaceError("novel export could not be written") from error
        try:
            manifest = self._write_export(
                stage,
                curation_run_id,
                expected_revision=expected_revision,
                episode_id=episode_id,
            )
            if target.exists():
                raise InputValidationError("output directory already exists")
            try:
                stage.rename(target)
            except FileExistsError as error:
                raise InputValidationError("output directory already exists") from error
            return {
                "output_dir": str(target),
                "manifest_path": str(target / "manifest.json"),
                "curation_run_id": curation_run_id,
                "revision": expected_revision,
                "episode_count": manifest["episode_count"],
                "exported_episode_count": manifest["exported_episode_count"],
                "counts": manifest["counts"],
                "run_counts": manifest["run_counts"],
            }
        except OSError as error:
            raise WorkspaceError("novel export could not be written") from error
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def episode_page(
        self,
        curation_run_id: int,
        episode_id: int,
        *,
        expected_revision: int,
        item_offset: int = 0,
        body_offset: int = 0,
        item_limit: int = 50,
        byte_budget: int = 48_000,
    ) -> dict[str, object]:
        if not isinstance(item_offset, int) or isinstance(item_offset, bool) or item_offset < 0:
            raise InputValidationError("item_offset must be a non-negative integer")
        if not isinstance(body_offset, int) or isinstance(body_offset, bool) or body_offset < 0:
            raise InputValidationError("body_offset must be a non-negative integer")
        if (
            not isinstance(item_limit, int)
            or isinstance(item_limit, bool)
            or not 1 <= item_limit <= 100
        ):
            raise InputValidationError("item_limit must be between 1 and 100")
        if (
            not isinstance(byte_budget, int)
            or isinstance(byte_budget, bool)
            or not 1_024 <= byte_budget <= MAX_NOVEL_RESPONSE_BYTES
        ):
            raise InputValidationError(
                f"byte_budget must be between 1024 and {MAX_NOVEL_RESPONSE_BYTES}"
            )
        with self._read_only_connection() as connection:
            document = self.episode_document(
                connection,
                curation_run_id,
                episode_id,
                revision=expected_revision,
            )
            included = cast(list[dict[str, object]], document["main_items"]) + cast(
                list[dict[str, object]], document["supplement_items"]
            )
            if item_offset > len(included):
                raise InputValidationError("item_offset is past the end of the episode")
            if item_offset == len(included) and body_offset:
                raise InputValidationError("body_offset requires an item at item_offset")
            result: dict[str, object] = {
                "format": NOVEL_EXPORT_FORMAT,
                "schema_version": NOVEL_EXPORT_SCHEMA_VERSION,
                "project_id": self.workspace.project.id,
                "curation_run_id": curation_run_id,
                "revision": expected_revision,
                "completeness": document["completeness"],
                "episode": document["episode"],
                "counts": document["counts"],
                "relation_status_counts": document["relation_status_counts"],
                "total_items": len(included),
                "item_offset": item_offset,
                "body_offset": body_offset,
                "item_limit": item_limit,
                "byte_budget": byte_budget,
                "items": [],
                "next_cursor": None,
            }
            response_limit = min(byte_budget, MAX_NOVEL_RESPONSE_BYTES)
            page_items = cast(list[dict[str, object]], result["items"])
            current_item = item_offset
            current_body = body_offset
            while current_item < len(included) and len(page_items) < item_limit:
                item = included[current_item]
                body = cast(dict[str, object], item["body"])
                text_value = str(body["effective_text"])
                if current_body > len(text_value):
                    raise InputValidationError("body_offset is past the end of the item")
                available = len(text_value) - current_body
                low, high = 0, available
                while low < high:
                    middle = (low + high + 1) // 2
                    candidate_item = self._page_item(
                        item,
                        current_body,
                        middle,
                        len(included),
                        current_item,
                        len(text_value),
                    )
                    candidate = dict(result)
                    candidate["items"] = [*page_items, candidate_item]
                    candidate["next_cursor"] = self._next_cursor(
                        current_item, current_body, middle, len(text_value), len(included)
                    )
                    if len(_compact_json(candidate).encode("utf-8")) <= response_limit:
                        low = middle
                    else:
                        high = middle - 1
                entry = self._page_item(
                    item,
                    current_body,
                    low,
                    len(included),
                    current_item,
                    len(text_value),
                )
                if available and low == 0:
                    if page_items:
                        result["next_cursor"] = {
                            "item_offset": current_item,
                            "body_offset": current_body,
                        }
                        break
                    raise InputValidationError("one novel item exceeds the response byte budget")
                page_items.append(entry)
                cursor = self._next_cursor(
                    current_item, current_body, low, len(text_value), len(included)
                )
                result["next_cursor"] = cursor
                if cursor is not None and int(cursor["item_offset"]) == current_item:
                    break
                current_item += 1
                current_body = 0
            if current_item >= len(included):
                result["next_cursor"] = None
            encoded = _compact_json(result).encode("utf-8")
            if len(encoded) > response_limit:
                raise InputValidationError("episode page metadata exceeds the response byte budget")
            return result

    def _page_item(
        self,
        item: dict[str, object],
        body_offset: int,
        returned_chars: int,
        total_items: int,
        item_offset: int,
        total_chars: int,
    ) -> dict[str, object]:
        body = cast(dict[str, object], item["body"])
        text_value = str(body["effective_text"])
        end = body_offset + returned_chars
        segments = cast(list[dict[str, object]], body["segments"])
        span_map = [
            {
                "ordinal": segment["ordinal"],
                "source_start_cp": segment["start_cp"],
                "source_end_cp": segment["end_cp"],
                "effective_start_cp": segment["effective_start_cp"],
                "effective_end_cp": segment["effective_end_cp"],
                "source_sha256": segment["source_sha256"],
                "effective_sha256": segment["effective_sha256"],
            }
            for segment in segments
        ]
        result = {key: value for key, value in item.items() if key != "body"}
        result["source_sha256"] = body["source_sha256"]
        result["effective_sha256"] = body["effective_sha256"]
        result["span_map"] = span_map
        result["body_chunk"] = {
            "offset": body_offset,
            "returned_chars": returned_chars,
            "total_chars": total_chars,
            "next_offset": end if end < total_chars else None,
            "complete": end >= total_chars,
            "sha256": body["effective_sha256"],
            "text": text_value[body_offset:end],
        }
        return result

    @staticmethod
    def _next_cursor(
        item_offset: int,
        body_offset: int,
        returned_chars: int,
        item_chars: int,
        total_items: int,
    ) -> dict[str, int] | None:
        next_body = body_offset + returned_chars
        if next_body < item_chars:
            return {"item_offset": item_offset, "body_offset": next_body}
        if item_offset + 1 < total_items:
            return {"item_offset": item_offset + 1, "body_offset": 0}
        return None

    def _write_export(
        self,
        stage: Path,
        curation_run_id: int,
        *,
        expected_revision: int,
        episode_id: int | None,
    ) -> dict[str, object]:
        with self._read_only_connection() as connection:
            run = _curation_row(connection, self.workspace.project.id, curation_run_id)
            current_revision = int(run["current_revision"])
            if expected_revision != current_revision:
                raise InputValidationError(
                    f"expected revision {expected_revision} does not match current revision "
                    f"{current_revision}"
                )
            episode_rows = connection.execute(
                """SELECT e.id, e.episode_order, e.order_state
                   FROM curation_episodes e WHERE e.curation_run_id=?
                     AND e.merged_into_episode_id IS NULL
                   ORDER BY """
                + CURATION_EPISODE_ORDER_BY,
                (curation_run_id,),
            ).fetchall()
            episodes = list(episode_rows)
            if episode_id is None:
                selected_ids = {int(row["id"]) for row in episodes}
            else:
                selected_ids = {episode_id}
                if episode_id not in {int(row["id"]) for row in episodes}:
                    raise InputValidationError("episode was not found in this curation")
            file_entries: list[dict[str, object]] = []
            episode_entries: list[dict[str, object]] = []
            counts = _empty_export_counts()
            file_index = 0
            for sequence, row in enumerate(episodes, start=1):
                current_id = int(row["id"])
                entry: dict[str, object] = {
                    "sequence": sequence,
                    "id": current_id,
                    "episode_order": _optional_int(row["episode_order"]),
                    "order_state": str(row["order_state"]),
                    "exported": current_id in selected_ids,
                }
                if current_id in selected_ids:
                    file_index = sequence
                    document = self.episode_document(
                        connection,
                        curation_run_id,
                        current_id,
                        revision=expected_revision,
                    )
                    filename = f"episode-{sequence:04d}.json"
                    payload = _encode_json(document)
                    self._write_bytes(stage / filename, payload)
                    episode_counts = cast(dict[str, int], document["counts"])
                    for key in counts:
                        counts[key] += episode_counts[key]
                    file_entry: dict[str, object] = {
                        "episode_id": current_id,
                        "episode_order": _optional_int(row["episode_order"]),
                        "order_state": str(row["order_state"]),
                        "file": filename,
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "item_count": episode_counts["total_items"],
                        "exported_included_count": episode_counts["exported_included"],
                    }
                    file_entries.append(file_entry)
                    entry.update({"file": filename, "sha256": file_entry["sha256"]})
                    entry["counts"] = episode_counts
                episode_entries.append(entry)
            if episode_id is not None and file_index == 0:
                raise InputValidationError("episode was not found in this curation")
            relation_counts = self._selected_relation_counts(
                connection, curation_run_id, selected_ids
            )
            run_item_counts = self._run_item_counts(connection, curation_run_id)
            unknown_order_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM curation_episodes WHERE curation_run_id=? "
                    "AND merged_into_episode_id IS NULL AND order_state='unknown'",
                    (curation_run_id,),
                ).fetchone()[0]
            )
            unassigned_diagnostics = self._unassigned_diagnostics(connection, curation_run_id)
            manifest: dict[str, object] = {
                "format": NOVEL_EXPORT_FORMAT,
                "schema_version": NOVEL_EXPORT_SCHEMA_VERSION,
                "project_id": self.workspace.project.id,
                "curation_run_id": curation_run_id,
                "revision": expected_revision,
                "rules_version": str(run["rules_version"]),
                "input_fingerprint": str(run["input_fingerprint"]),
                "source_completeness": {
                    "source_status": str(run["source_status"]),
                    "article_coverage": str(run["article_coverage"]),
                },
                "episode_count": len(episodes),
                "exported_episode_count": len(file_entries),
                "selected_episode_ids": sorted(selected_ids),
                "episodes": episode_entries,
                "counts": counts,
                "run_counts": {
                    "total_items": run_item_counts["total"],
                    "included": run_item_counts["included"],
                    "excluded": run_item_counts["excluded"],
                    "pending": run_item_counts["pending"],
                    "held": run_item_counts["held"],
                    "unknown_order": unknown_order_count,
                    "unassigned": run_item_counts["unassigned"],
                },
                "relation_status_counts": relation_counts,
                "run_item_counts": run_item_counts,
                "unassigned_diagnostics": unassigned_diagnostics,
                "files": file_entries,
            }
            self._write_bytes(stage / "manifest.json", _encode_json(manifest))
        return manifest

    def _run_item_counts(
        self, connection: sqlite3.Connection, curation_run_id: int
    ) -> dict[str, int]:
        row = connection.execute(
            """SELECT COUNT(*) total,
                      SUM(CASE WHEN i.acceptance='included' THEN 1 ELSE 0 END) included,
                      SUM(CASE WHEN i.acceptance='excluded' THEN 1 ELSE 0 END) excluded,
                      SUM(CASE WHEN i.acceptance='pending' THEN 1 ELSE 0 END) pending,
                      SUM(CASE WHEN COALESCE(i.eligibility,s.eligibility)='held' THEN 1 ELSE 0 END)
                        held,
                      SUM(CASE WHEN i.episode_id IS NULL THEN 1 ELSE 0 END) unassigned
               FROM curation_items i LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
               WHERE i.curation_run_id=?""",
            (curation_run_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceError("curation item counts could not be read")
        return {
            key: int(row[key] or 0)
            for key in ("total", "included", "excluded", "pending", "held", "unassigned")
        }

    def _unassigned_diagnostics(
        self, connection: sqlite3.Connection, curation_run_id: int
    ) -> list[dict[str, object]]:
        rows = connection.execute(
            """SELECT i.*, NULL projected_episode_order, NULL projected_order_state,
                      s.eligibility, s.reason_code, s.resolution_status,
                      s.body_sha256 seed_body_sha256, pc.actor_status actor_status_i4a,
                      pc.work_belonging i4a_work_belonging
               FROM curation_items i LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
               LEFT JOIN post_classifications pc
                 ON pc.id=COALESCE(i.classification_post_id,s.classification_post_id)
               WHERE i.curation_run_id=? AND i.episode_id IS NULL ORDER BY i.id""",
            (curation_run_id,),
        ).fetchall()
        diagnostics: list[dict[str, object]] = []
        for row in rows:
            item = self.projection._project_item(connection, row)
            item_id = cast(int, item["id"])
            relations = self._relations(connection, curation_run_id, -1, item_id)
            diagnostics.append(
                self._diagnostic(item, stale=bool(item["stale"]), relations=relations)
            )
        return diagnostics

    def _selected_relation_counts(
        self,
        connection: sqlite3.Connection,
        curation_run_id: int,
        episode_ids: set[int],
    ) -> dict[str, int]:
        counts = {"applied": 0, "rejected": 0, "pending": 0}
        if not episode_ids:
            return counts
        episode_values = tuple(sorted(episode_ids))
        placeholders = ",".join("?" for _episode_id in episode_values)
        rows = connection.execute(
            """SELECT DISTINCT r.id, r.status FROM curation_relations r
               LEFT JOIN curation_items source ON source.id=r.source_item_id
               LEFT JOIN curation_items target ON target.id=r.target_item_id
               WHERE r.curation_run_id=? AND (
                 source.episode_id IN ("""
            + placeholders
            + ") OR target.episode_id IN ("
            + placeholders
            + ") OR r.target_episode_id IN ("
            + placeholders
            + "))",
            (curation_run_id, *episode_values, *episode_values, *episode_values),
        ).fetchall()
        for row in rows:
            status = str(row["status"])
            if status in counts:
                counts[status] += 1
        return counts

    def _write_bytes(self, path: Path, payload: bytes) -> None:
        with path.open("xb") as output:
            output.write(payload)

    @contextmanager
    def _read_only_connection(self) -> Iterator[sqlite3.Connection]:
        uri = f"{self.workspace.db_path.as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN")
            ensure_supported_schema(connection)
            yield connection
        finally:
            connection.close()

    def episode_document(
        self,
        connection: sqlite3.Connection,
        curation_run_id: int,
        episode_id: int,
        *,
        revision: int,
    ) -> dict[str, object]:
        run = _curation_row(connection, self.workspace.project.id, curation_run_id)
        current_revision = int(run["current_revision"])
        if revision != current_revision:
            raise InputValidationError(
                f"expected revision {revision} does not match current revision {current_revision}"
            )
        episode = connection.execute(
            """SELECT e.*,
                      (SELECT ao.title FROM article_observations ao
                       WHERE ao.parse_id=e.source_article_parse_id LIMIT 1) source_article_title
               FROM curation_episodes e
               WHERE e.curation_run_id=? AND e.id=? AND e.merged_into_episode_id IS NULL""",
            (curation_run_id, episode_id),
        ).fetchone()
        if episode is None:
            raise InputValidationError("episode was not found in this curation")
        article_rows = connection.execute(
            """SELECT ea.article_parse_id, ea.article_order, ea.order_state,
                      ea.order_evidence_json, p.title
               FROM curation_episode_articles ea
               JOIN parse_records p ON p.id=ea.article_parse_id
               WHERE ea.curation_run_id=? AND ea.episode_id=?
               ORDER BY ea.article_order, ea.article_parse_id""",
            (curation_run_id, episode_id),
        ).fetchall()
        rows = connection.execute(
            """SELECT i.*, e.episode_order projected_episode_order,
                      e.order_state projected_order_state,
                      s.eligibility, s.reason_code, s.resolution_status,
                      s.body_sha256 seed_body_sha256, pc.actor_status actor_status_i4a,
                      pc.work_belonging i4a_work_belonging
               FROM curation_items i
               LEFT JOIN curation_seed_items s ON s.id=i.seed_item_id
               LEFT JOIN curation_episodes e
                 ON e.id=i.episode_id AND e.curation_run_id=i.curation_run_id
                    AND e.merged_into_episode_id IS NULL
               LEFT JOIN post_classifications pc
                 ON pc.id=COALESCE(i.classification_post_id,s.classification_post_id)
               WHERE i.curation_run_id=? AND i.episode_id=?
               ORDER BY """
            + CURATION_ITEM_ORDER_BY,
            (curation_run_id, episode_id),
        ).fetchall()
        main_items: list[dict[str, object]] = []
        supplement_items: list[dict[str, object]] = []
        diagnostics: list[dict[str, object]] = []
        counts = {
            "total_items": len(rows),
            "included": 0,
            "exported_included": 0,
            "excluded": 0,
            "pending": 0,
            "held": 0,
            "stale": 0,
            "unknown_order": int(str(episode["order_state"]) == "unknown"),
        }
        relation_counts = {"applied": 0, "rejected": 0, "pending": 0}
        counted_relations: set[int] = set()
        for row in rows:
            item = self.projection._project_item(connection, row)
            item_id = cast(int, item["id"])
            acceptance = str(item["acceptance"])
            counts[acceptance] += 1
            if item["eligibility"] == "held":
                counts["held"] += 1
            stale = bool(item["stale"])
            if stale:
                counts["stale"] += 1
            relations = self._relations(connection, curation_run_id, episode_id, item_id)
            for relation in relations:
                relation_id = cast(int, relation["relation_id"])
                status = str(relation["status"])
                if status in relation_counts and relation_id not in counted_relations:
                    relation_counts[status] += 1
                    counted_relations.add(relation_id)
            if acceptance != "included" or stale or item["section"] not in {"main", "supplement"}:
                diagnostics.append(self._diagnostic(item, stale=stale, relations=relations))
                continue
            try:
                segments = self.projection.effective_segments(connection, item_id, curation_run_id)
            except InputValidationError:
                counts["stale"] += 1
                diagnostics.append(
                    self._diagnostic(
                        item, stale=True, relations=relations, extra="body_unavailable"
                    )
                )
                continue
            effective_text = "".join(str(segment["effective_text"]) for segment in segments)
            source = self._source(connection, item)
            selected = {
                "item_id": item_id,
                "episode_id": episode_id,
                "section": str(item["section"]),
                "role": str(item["role"]),
                "item_order": cast(int, item["item_order"]),
                "reason": str(item["reason"]),
                "classification_post_id": item["classification_post_id"],
                "semantic_result_ids": item["semantic_result_ids"],
                "semantic_work_belonging": item["semantic_work_belonging"],
                "semantic_post_kind": item["semantic_post_kind"],
                "source": source,
                "body": {
                    "source_sha256": item["source_body_sha256"],
                    "effective_text": effective_text,
                    "effective_sha256": _sha256_text(effective_text),
                    "segments": segments,
                },
                "relations": relations,
            }
            if item["section"] == "main":
                main_items.append(selected)
            else:
                supplement_items.append(selected)
            counts["exported_included"] += 1
        return {
            "format": NOVEL_EXPORT_FORMAT,
            "schema_version": NOVEL_EXPORT_SCHEMA_VERSION,
            "project_id": self.workspace.project.id,
            "curation_run_id": curation_run_id,
            "revision": revision,
            "completeness": {
                "source_status": str(run["source_status"]),
                "article_coverage": str(run["article_coverage"]),
            },
            "episode": {
                "id": episode_id,
                "episode_order": _optional_int(episode["episode_order"]),
                "order_state": str(episode["order_state"]),
                "title": _optional_string(episode["title"]),
                "source_article_parse_id": _optional_int(episode["source_article_parse_id"]),
                "source_article_title": _optional_string(episode["source_article_title"]),
                "articles": [
                    {
                        "parse_id": int(article["article_parse_id"]),
                        "ordinal": int(article["article_order"]),
                        "order_state": str(article["order_state"]),
                        "order_evidence": _json_object(str(article["order_evidence_json"])),
                        "title": _optional_string(article["title"]),
                    }
                    for article in article_rows
                ],
            },
            "counts": counts,
            "relation_status_counts": relation_counts,
            "main_items": main_items,
            "supplement_items": supplement_items,
            "diagnostics": diagnostics,
        }

    def _source(self, connection: sqlite3.Connection, item: dict[str, object]) -> dict[str, object]:
        observation_id = _optional_int(item["post_observation_id"])
        original_post_id = _optional_int(item["original_post_id"])
        observation = None
        if observation_id is not None and original_post_id is not None:
            observation = connection.execute(
                """SELECT o.original_number, o.datetime_iso, o.datetime_raw,
                          p.original_number post_original_number
                   FROM post_observations o LEFT JOIN posts p ON p.id=o.post_id
                   WHERE o.id=? AND o.post_id=?""",
                (observation_id, original_post_id),
            ).fetchone()
        return {
            "article_parse_id": item["article_parse_id"],
            "article_ordinal": item["listed_ordinal"],
            "post_parse_id": item["body_reference"]["parse_id"]
            if isinstance(item["body_reference"], dict)
            else None,
            "post_ordinal": item["body_reference"]["ordinal"]
            if isinstance(item["body_reference"], dict)
            else None,
            "post_observation_id": observation_id,
            "original_post_id": original_post_id,
            "original_post_number": (
                _optional_int(observation["original_number"] or observation["post_original_number"])
                if observation is not None
                else None
            ),
            "datetime_iso": _optional_string(observation["datetime_iso"])
            if observation is not None
            else None,
            "datetime_raw": _optional_string(observation["datetime_raw"])
            if observation is not None
            else None,
        }

    def _relations(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        episode_id: int,
        item_id: int,
    ) -> list[dict[str, object]]:
        rows = connection.execute(
            """SELECT * FROM curation_relations WHERE curation_run_id=?
               AND (source_item_id=? OR target_item_id=? OR target_episode_id=?) ORDER BY id""",
            (run_id, item_id, item_id, episode_id),
        ).fetchall()
        relations: list[dict[str, object]] = []
        for row in rows:
            source = self._relation_source(connection, run_id, int(row["source_item_id"]))
            evidence = _json_object(str(row["evidence_json"]))
            relations.append(
                {
                    "relation_id": int(row["id"]),
                    "relation_type": str(row["relation_type"]),
                    "status": str(row["status"]),
                    "source_item_id": int(row["source_item_id"]),
                    "target_item_id": _optional_int(row["target_item_id"]),
                    "target_episode_id": _optional_int(row["target_episode_id"]),
                    "target_start_cp": _optional_int(row["target_start_cp"]),
                    "target_end_cp": _optional_int(row["target_end_cp"]),
                    "reason": str(row["reason"]),
                    "evidence": evidence,
                    "evidence_observation_ids": evidence.get("observation_ids", []),
                    "replacement_kind": _optional_string(row["replacement_kind"]),
                    "replacement_text": _optional_string(row["replacement_text"]),
                    "source_body_sha256": _optional_string(row["source_body_sha256"]),
                    "target_body_sha256": _optional_string(row["target_body_sha256"]),
                    "source": source,
                }
            )
        return relations

    def _relation_source(
        self, connection: sqlite3.Connection, run_id: int, item_id: int
    ) -> dict[str, object]:
        row = connection.execute(
            """SELECT i.original_post_id, i.post_observation_id, i.post_parse_id, i.post_ordinal,
                      po.original_number, po.datetime_iso, po.datetime_raw
               FROM curation_items i LEFT JOIN post_observations po
                 ON po.id=i.post_observation_id AND po.post_id=i.original_post_id
               WHERE i.curation_run_id=? AND i.id=?""",
            (run_id, item_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError("curation relation source item was not found")
        return {
            "original_post_id": _optional_int(row["original_post_id"]),
            "post_observation_id": _optional_int(row["post_observation_id"]),
            "post_parse_id": _optional_int(row["post_parse_id"]),
            "post_ordinal": _optional_int(row["post_ordinal"]),
            "original_post_number": _optional_int(row["original_number"]),
            "datetime_iso": _optional_string(row["datetime_iso"]),
            "datetime_raw": _optional_string(row["datetime_raw"]),
        }

    @staticmethod
    def _diagnostic(
        item: dict[str, object],
        *,
        stale: bool,
        relations: list[dict[str, object]],
        extra: str | None = None,
    ) -> dict[str, object]:
        reasons: list[str] = []
        if item["acceptance"] != "included":
            reasons.append(str(item["acceptance"]))
        if item["eligibility"] == "held":
            reasons.append("held")
        if stale:
            reasons.append(extra or "stale")
        if item["section"] not in {"main", "supplement"}:
            reasons.append("no_novel_section")
        return {
            "item_id": cast(int, item["id"]),
            "acceptance": str(item["acceptance"]),
            "section": str(item["section"]),
            "role": str(item["role"]),
            "reason": str(item["reason"]),
            "reason_code": item["reason_code"],
            "eligibility": item["eligibility"],
            "resolution_status": item["resolution_status"],
            "stale": stale,
            "diagnostic_reasons": reasons,
            "source": {
                "article_parse_id": item["article_parse_id"],
                "article_ordinal": item["listed_ordinal"],
                "post_parse_id": item["body_reference"]["parse_id"]
                if isinstance(item["body_reference"], dict)
                else None,
                "post_ordinal": item["body_reference"]["ordinal"]
                if isinstance(item["body_reference"], dict)
                else None,
                "post_observation_id": item["post_observation_id"],
                "source_sha256": item["source_body_sha256"],
            },
            "relation_ids": [cast(int, relation["relation_id"]) for relation in relations],
        }


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _optional_int(value: object) -> int | None:
    return None if value is None else int(cast(int, value))


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)


def _json_object(value: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise WorkspaceError("stored curation evidence is invalid JSON") from error
    if not isinstance(parsed, dict):
        raise WorkspaceError("stored curation evidence is not an object")
    return cast(dict[str, object], parsed)
