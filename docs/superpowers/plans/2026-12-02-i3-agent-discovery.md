# I3 Agent Discovery Implementation Plan

> **For agentic workers:** Use `superpowers:executing-plans` inline. Steps use checkbox syntax for tracking.

**Goal:** Implement I3-A/B as persistent discovery, deterministic article matching, and an authenticated MCP interface that lets ChatGPT drive search, acquisition, parsing, and decisions.

**Architecture:** Extend the existing SQLite v2 contract transactionally to v3 while preserving I1/I2 observations. Put discovery, search, matching, and decision history in a reusable service/repository layer, then expose it through MCP and retain existing CLI behavior. Restrict the MCP acquisition path to public HTTP destinations and return explicitly paged, byte-bounded data.

**Tech Stack:** Python 3.14, SQLite, httpx, official MCP Python SDK, Streamable HTTP, uv, pytest/pytest-xdist, Ruff, mypy.

**Spec:** `docs/i3-agent-discovery-design.md` (DRAFT; this user request supplies the implementation contract and supersedes the earlier autonomous-search direction).

## Global Constraints

- Keep Windows-native Python 3.14 and uv as the supported development path.
- Preserve original response bytes, fetch records, parse records, and observations through v2-to-v3 migration.
- Keep ordinary tests offline, isolated with `tmp_path`, and safe for pytest-xdist.
- Keep product Python files at or below 65,536 UTF-8 bytes and 1,500 physical lines.
- Do not implement an LLM client, autonomous discovery loop, generic web search API, workflow engine, or GUI.
- Keep `docs/i3-agent-discovery-design.md` in DRAFT state.
- Use only the requested checkout and its declared test workspace; do not access the prior stray files or create a worktree or subagent.

## Review Focus

- A v2 migration failure must roll back the DDL and preserve all previous I1/I2 records; test transactional rollback and hash readback in Task 1.
- The same underlying post observed in multiple parses must not appear as separate thread candidates; test grouped identities and observation references in Task 2.
- Empty, missing, deleted, short, and contradictory evidence must remain distinguishable and weak evidence must not become a machine match; test each in Task 2.
- A redirect from a public URL to loopback/private/link-local must be stopped before its request; test IPv4, IPv6, DNS, and redirects in Task 3.
- A very large AA body and large result sets must remain paged and byte-bounded with a usable continuation offset; test body slicing and response bounds in Task 3.

---

### Task 1: Schema v3 and observation state

**Files:**
- Modify: `src/aaarchive/database.py`
- Modify: `src/aaarchive/workspace.py`
- Modify: `src/aaarchive/parsing/models.py`
- Modify: `src/aaarchive/parsing/adapters/fc2.py`
- Modify: `src/aaarchive/parsing/repository.py`
- Test: `tests/test_migration_v3.py`
- Test: `tests/test_parsing_service.py`
- Modify: `tests/test_migration_v2.py`

**Interfaces:**
- Produces `SCHEMA_VERSION == 3`, `migrate_schema(connection) -> bool`, and a `body_state` value (`present`, `empty`, `missing`, `deleted`, or `unknown`) persisted for parsed original and listed-post observations.
- Creates `discovery_candidates`, `candidate_evidence`, `match_runs`, `match_candidates`, and `match_decisions` with foreign keys and project scoping.

- [x] Add tests that migrate v2 to v3 without changing fetch/raw/parse/observation rows, and migrate v1 through v2 to v3.
- [x] Run the new migration tests and confirm they fail against the v2 schema.
- [x] Add a simulated v3 DDL failure test proving rollback preserves `user_version` and every I2 table.
- [x] Implement v1-to-v3 and v2-to-v3 migration in one transaction; new workspaces start at v3; verify v3 schema and unknown-version rejection.
- [x] Preserve the distinction between missing FC2 `dd`, empty body, deleted marker, and stored body when saving post observations.
- [x] Run `uv run pytest -n 0 tests/test_migration_v3.py tests/test_migration_v2.py tests/test_parsing_service.py` (13 passed) and `uv run pytest -n 0 tests/test_workspace.py tests/test_cli_parsing.py` (15 passed); both exit 0.

### Task 2: Search, candidate history, matching, and decisions

**Files:**
- Create: `src/aaarchive/discovery/__init__.py`
- Create: `src/aaarchive/discovery/models.py`
- Create: `src/aaarchive/discovery/repository.py`
- Create: `src/aaarchive/discovery/service.py`
- Create: `src/aaarchive/discovery/matching.py`
- Test: `tests/test_discovery.py`
- Test: `tests/test_matching.py`

**Interfaces:**
- `DiscoveryService(workspace)` exposes paged `search_threads`, `search_posts`, `add_candidate`, `list_candidates`, `match_article`, `get_match`, `decide_match`, and `status` operations.
- Search reads `board_index_entries`, `thread_observations`, `post_observations`, and `listed_posts`; results contain stable table observation IDs and parse IDs.
- `match_article(article_parse_id, candidate_parse_ids)` fingerprints parse fingerprints plus rule revision; decisions append increasing revisions and never overwrite earlier decisions.

- [x] Test title/board/thread-key filters, post number/trip/uid/date/body filters, exact totals, and offset pagination over fixture observations.
- [x] Test exact metadata/body evidence, newline/NFC-only normalization, empty/missing/deleted/short bodies, conflicting metadata, and same-number posts in different threads.
- [x] Test two parses of one canonical thread are grouped as one thread candidate while exposing every source observation ID.
- [x] Test partial article/thread parses remain usable and reruns/new candidates preserve earlier `MatchRun` and `MatchDecision` rows.
- [x] Implement SQL repository methods and a simple deterministic matcher; keep mechanical results distinct from agent/human decisions.
- [x] Run `uv run pytest -n 0 tests/test_discovery.py tests/test_matching.py` (11 passed, exit 0).

### Task 3: MCP tools, workspace registry, bounded output, and URL policy

**Files:**
- Create: `src/aaarchive/mcp/__init__.py`
- Create: `src/aaarchive/mcp/server.py`
- Create: `src/aaarchive/mcp/projects.py`
- Create: `src/aaarchive/mcp/tools.py`
- Create: `src/aaarchive/mcp/auth.py`
- Create: `src/aaarchive/mcp/security.py`
- Modify: `src/aaarchive/http_acquisition.py`
- Modify: `src/aaarchive/acquisition.py`
- Modify: `pyproject.toml`, `uv.lock`
- Create: `scripts/mcp_smoke.py`
- Test: `tests/test_mcp.py`
- Test: `tests/test_mcp_auth.py`

**Interfaces:**
- MCP exposes `describe`, `project_list/create/status`, `source_add/list`, `acquire_parse`, `parsed_list/get`, `search_threads/posts`, `candidate_add/list`, `match_article/get/decide`, and `discovery_status` tools.
- Workspace roots are configured explicitly; MCP accepts only registered project IDs and never takes file paths or commands from a caller.
- Every MCP result is JSON with pagination/truncation metadata and a hard 60 KiB UTF-8 cap; full post bodies require opt-in and support bounded character offsets.
- `AcquisitionService` accepts an optional URL validator, invoked before cache reuse and before each network request/redirect when configured for MCP.

- [x] Add the official MCP SDK dependency and confirm Python 3.14 resolution so tests can exercise its installed client/server.
- [x] Add SDK initialize/list/call, tool-service, workspace-root isolation, bearer-token, OAuth metadata, and response-size coverage.
- [x] Reject loopback/private/link-local literals, hostnames resolving to restricted addresses, and public-to-private redirects before the redirect target is requested.
- [x] Add SDK client integration coverage over isolated Streamable HTTP using fictional pages; verify acquire → parse → search → match → decision readback and `health`.
- [x] Wire the local smoke bearer token through `AAARCHIVE_MCP_TOKEN` and default to loopback with a configurable port.
- [x] Implement thin tools over I1/I2 and discovery services. Limit multi-URL acquire/parse calls to two sequential URLs and preserve failed/partial/unsupported statuses.
- [x] Implement explicit workspace-root registration/creation and bounded paging/body slices, including next body offset for a large AA.
- [x] Apply public-destination validation to initial and redirect URLs only on MCP acquisition; keep existing I1 CLI behavior compatible.
- [x] Run `uv run pytest -n 0 tests/test_mcp.py tests/test_mcp_auth.py` (5 passed, exit 0); broader migration/parse/discovery/matching/MCP focused suite passed 44 tests.

### Task 4: CLI/server instructions and acceptance record

**Files:**
- Modify: `README.md`
- Modify: `src/aaarchive/cli.py` only if a shared service CLI entry is required

- [x] Document the v3 migration command and the I3 service/tool contracts without changing the DRAFT label.
- [x] Document Windows setup, allowed workspace roots, existing I2 workspace registration, token environment variable, loopback server command/port override, health and MCP initialize/tools/list/call checks, and the separate user steps needed for a ChatGPT connection.
- [x] Record local fixture MCP smoke outcomes and explicitly leave real ChatGPT connection and I3-C exploration unclaimed/unrun.
- [x] Review the README acceptance record and run `git diff --check` (exit 0 before staging; rerun at stage-0 below).

### Task 5: Full verification and delivery

**Files:** all changed files from Tasks 1–4.

- [x] Run `uv sync --python 3.14` (exit 0).
- [x] Run Ruff lint, Ruff format check, and mypy strict (all exit 0).
- [x] Run `uv run pytest -n auto` (113 passed, 8 workers, exit 0), `uv run pytest -n 0` (113 passed, exit 0), and focused I3-related tests (44 passed, exit 0).
- [x] Run worktree and stage-0 code-size inspection (54 Python files, each exit 0); run `git diff --check` and `git diff --cached --check` (each exit 0).
- [x] Confirm the explicit staged file list contains only code, tests, documentation, and lock/config files; no real project content, secrets, or ignored smoke workspace files are staged.
- [x] Commit the I3-A/B changes (`f76b423d2eb2b49ce732410bc73fc50dda981ac6`) and push only `codex/aaarchive-i3-agent-discovery`; do not merge or update main.
