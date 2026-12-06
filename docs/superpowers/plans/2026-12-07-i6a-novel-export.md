# I6-A Novel Export Implementation Plan

> **For agentic workers:** Use `superpowers:executing-plans` task-by-task. Project scope requires one agent and the current checkout only.

**Goal:** Export a pinned I5 curation revision as episode-separated, hash-verifiable JSON and provide bounded MCP episode reads.

**Architecture:** Reuse the existing curation item projection and effective correction logic, exposing selected segments alongside the legacy concatenation. A read-only snapshot service owns JSON construction, atomic directory publication, and revision-pinned MCP paging; CLI and MCP remain thin callers.

**Tech Stack:** Python 3.14, SQLite read-only transactions, existing MCP SDK, pytest-xdist, Ruff, strict mypy.

**Spec:** `docs/superpowers/specs/2026-12-07-i6a-novel-export-design.md`

## Global Constraints

- Current feature branch only; no additional worktree or subagent.
- No schema migration, I5 edit, source mutation, LLM call, NovelProduction change, or MCP restart.
- Source text/effective text preserve exact whitespace; only included content enters main/supplement.
- MCP JSON responses remain at or below 60 KiB; export destinations are never overwritten.
- Source and article partial/unknown states are reported without a blanket export gate.

## Review Focus

- Concurrent curation edits cannot mix revisions across exported files or MCP pages.
- Multi-span corrections retain per-span boundaries while joined text and SHA match I5 projection.
- UTF-8 byte budgets split long Unicode posts without losing or duplicating characters.
- Excluded/pending/stale and bonus/reference content cannot leak into default main text.
- A failed or repeated filesystem export cannot expose partial output or replace an existing export.

---

### Task 1: Share effective span projection and snapshot document contract

**Files:** `src/aaarchive/curation/projection.py`; create `src/aaarchive/curation/novel_export.py`; test `tests/test_novel_export.py`.

**Interfaces:** `CurationProjection.effective_segments(connection, item_id, run_id) -> list[dict[str, object]]`; `NovelExportService(workspace).episode_document(connection, run_id, episode_id, revision) -> dict[str, object]`.

- [x] Add a failing test with two selected spans and an applied literal correction containing leading/trailing whitespace, tab, newline, and fullwidth space. Assert segment texts/bounds, legacy concatenation, source/effective hashes, role, and source locator.
- [x] Add a failing test that excluded/pending/held/stale items appear only as body-free diagnostics and partial source is retained without rejecting export.
- [x] Run `uv run pytest -n 0 tests/test_novel_export.py -q`; expected failures identify missing segment/export API.
- [x] Implement segment projection by extracting the existing correction algorithm; keep `_effective_body` equal to segment concatenation. Build episode JSON from one SQLite connection and preserve relation evidence separately.
- [x] Rerun the focused tests and existing projection/correction tests.

### Task 2: Read-only all/one episode CLI export and atomic manifest

**Files:** `src/aaarchive/curation/novel_export.py`, `src/aaarchive/cli.py`; tests `tests/test_novel_export.py`, `tests/test_cli.py`.

**Interfaces:** `NovelExportService.export(curation_run_id, expected_revision, output_dir, episode_id=None) -> dict[str, object]`; CLI `curation export` arguments `--workspace`, `--curation-run-id`, `--expected-revision`, `--output`, optional `--episode-id`.

- [x] Test all-episode files, one-episode files, file hashes, revision mismatch, failed-write cleanup, and refusal to overwrite an existing destination.
- [x] Implement URI `mode=ro`, `query_only`, explicit read transaction, numeric filenames, UTF-8 JSON, SHA-256 manifest, staging directory, and single directory publish.
- [x] Run focused service and CLI tests; verify the CLI path contains no title-derived filename.

### Task 3: Revision-pinned, byte-budgeted MCP episode paging

**Files:** create `src/aaarchive/mcp/curation_tools.py`; modify `src/aaarchive/mcp/tools.py`; test `tests/test_mcp_novel_export.py`.

**Interfaces:** `NovelExportService.episode_page(curation_run_id, episode_id, expected_revision, *, item_offset=0, body_offset=0, item_limit=50, byte_budget=48_000) -> dict[str, object]`; MCP tool `novel_episode_page` exposes those fields plus `project_id`.

- [x] Test several small items in one page, a 100 KiB multibyte item split across pages and reconstructed exactly, explicit span map, revision conflict between pages, and serialized response <= 60 KiB.
- [x] Implement item/body offsets and byte-aware chunk sizing. Move existing curation tool registration to the focused module so `tools.py` stays within the source line/byte limits. Add tool name and limits to `describe`.
- [x] Run new MCP tests and existing MCP curation integration tests.

### Task 4: Contract and operational closeout

**Files:** `docs/superpowers/specs/2026-12-07-i6a-novel-export-design.md`, `docs/superpowers/plans/2026-12-07-i6a-novel-export.md`, `docs/i6a-novel-export-closeout.md`, `README.md`.

- [x] Document CLI/MCP examples, versioned payload, partial/unknown handling, production counts, and the partial-source constraint.
- [x] On a SQLite Backup API copy of the named workspace, run the CLI export for all 120 episodes at revision 160. Verify included/excluded/applied/rejected/pending/stale totals, per-episode included counts, corrected text, multispan boundaries, and every manifest file hash; keep output under ignored `workspace/exports`.
- [x] Run `uv run pytest -n auto`, `uv run pytest -n 0`, Ruff check/format, `uv run mypy`, size check, and `git diff --check`; read each final exit code.
- [x] Review changed files, commit and push the feature branch. Do not merge main or restart MCP.
