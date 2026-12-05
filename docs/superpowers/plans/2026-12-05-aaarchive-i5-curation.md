# AAArchive I5-A Implementation Plan

> **For agentic workers:** Use `superpowers:executing-plans` task-by-task. No subagents or worktrees per project instructions.

**Goal:** Add a schema-v6 curation snapshot and revisioned episode, acceptance, span, relation, and attribution operations over immutable I4-A/B inputs.

**Architecture:** Keep validation and edit semantics in `curation.service`, SQLite ownership in `curation.repository`, typed API records in focused model files, and MCP/CLI as thin callers. Seed occurrences and unassigned posts as references; retain edits/revisions separately from I4 snapshots and raw observations.

**Tech Stack:** Python 3.14, SQLite, existing MCP SDK, pytest-xdist, Ruff, strict mypy.

**Spec:** `docs/i5-curation-design.md` and the I5-A contract supplied by the user.

## Global Constraints

- Current checkout only; no subagents or additional worktrees.
- Never stop the production MCP/Tunnel or write the production DB/raw artifacts.
- Preserve schema-v5 and I1–I4 data; migration is transactional and explicit.
- No source text, DB, model input/output, secrets, or personal paths in Git.
- Standard pytest parallel and serial checks, Ruff, strict mypy, size check, and diff check.

## Review Focus

- Conflicting semantic results for one post remain held rather than silently selected.
- Uncertain article order stays provisional/unknown instead of becoming parse-ID order.
- Multi-span edits use Unicode codepoint offsets and the exact source digest.
- Reanalysis makes attribution overrides stale without changing I4-A values.
- Mixed valid/invalid batch edits are atomic and old revisions cannot overwrite current work.

---

### Task 1: Schema v6

**Files:** `src/aaarchive/database.py`, `src/aaarchive/curation/schema.py`, `src/aaarchive/workspace.py`, `src/aaarchive/cli.py`; migration tests.

- [ ] Add failing v5→v6 tests for preserved v1–v5 rows, rollback, no-op re-run, and new workspace v6.
- [ ] Add only curation tables/indexes/triggers and update schema validators/latest-version descriptions.
- [ ] Run migration tests in parallel and serial modes.

### Task 2: Core immutable input and seed

**Files:** `src/aaarchive/curation/models.py`, `repository.py`, `service.py`; focused tests.

- [ ] Test project/run/article/result scope, explicit order evidence, conflicting semantic results, and input reuse.
- [ ] Load selected article occurrences and not-listed author posts as references with digest and source IDs.
- [ ] Seed 1 provisional episode per article while keeping candidates pending and held diagnostics visible.

### Task 3: Revisioned edits and projection

**Files:** curation models/repository/service; focused tests.

- [ ] Test atomic/idempotent expected-revision batches, episode/order/item edits, article batch acceptance, exclusions, and explicit cross-episode references.
- [ ] Test Unicode spans, stale digests, target/source correction references, overlap conflicts, and pending notices.
- [ ] Add bounded episode/candidate/projection/progress reads and scoped stale-aware author overrides.

### Task 4: Interfaces and documentation

**Files:** `src/aaarchive/mcp/tools.py`, `src/aaarchive/cli.py`, `README.md`, `docs/{architecture,data-model,roadmap}.md`, I5 tests.

- [ ] Add create/list/get/episodes/candidates/apply/projection/progress tools and describe limits.
- [ ] Add structured CLI entry points that delegate to the same core service.
- [ ] Verify a fixture end-to-end through the MCP SDK and CLI.

### Task 5: Isolated real-data proof and closeout

- [ ] Copy the specified production DB using SQLite backup API and preserve/verify the source remains unchanged.
- [ ] Run migration, seed 120/8437/296, pagination, selected edits, and two scoped author overrides only on the isolated copy.
- [ ] Run requested quality checks, stage-0/worktree size checks, inspect the diff, commit related files, and push the branch without merge/PR.
