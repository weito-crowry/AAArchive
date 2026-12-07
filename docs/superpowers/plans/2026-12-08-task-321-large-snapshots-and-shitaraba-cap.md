# TaskHub #321 大規模snapshotとしたらばcap識別 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 213記事を分類・curation snapshotへ入力できる上限に揃え、boardを限定した明示的なしたらばcap識別を追加する。

**Architecture:** 共通の入力上限を1,000件にし、service、MCP JSON Schema、describe、CLI helpで共有する。作者identityへ不変なcap alias行を追加し、完全一致名・provider・board・tripなし・根拠でのみ分類する。schema v6からv7へ加算migrationする。

**Tech Stack:** Python 3.14、SQLite、FastMCP/MCP tool schema、pytest、Ruff、mypy。

**Spec:** TaskHub #321のユーザー指示、`docs/i4-author-classification-design.md`、`docs/i5-curation-design.md`。

## Global Constraints

- 記事parse IDとselected match run IDの上限、curation article order上限はすべて1,000件。
- 通常のページング上限と60 KiB応答上限を維持する。
- 既存trip aliasとidentity・classification・semantic・curationの過去snapshotを変更しない。
- 実データのmigration・分類・curationはSQLite Backup APIで作る一時コピーだけに行う。
- push、merge、本番DB・サービスへの変更を行わない。

## Review Focus

- 1,000件の入力がSQLite parameter上限とMCP/CLI処理を通るか。
- cap名の類似表記、別boardの同名、trip付きの同名を誤認しないか。
- v6→v7移行が既存データを保ち、再実行時にno-opか。
- run mappingやpartial coverageを入力配列順だけで誤認しないか。

---

### Task 1: 大規模snapshot入力上限

**Files:** `src/aaarchive/limits.py`、`classification/service.py`、`curation/service.py`、`mcp/tools.py`、`mcp/curation_tools.py`、`cli.py`、対応テスト。

- [ ] 分類・curationの上限境界、MCP `maxItems`、describe値、CLI helpの失敗テストを書く。
- [ ] 1,000件を共通定数にまとめ、必要なSQLite ID lookupを小分けにして変数上限に依存しないようにする。
- [ ] MCP schema/describeとCLI helpを共通定数から生成し、ページング・応答上限は変えない。
- [ ] 対象テストとschema検査を実行する。

### Task 2: board限定したらばcap alias

**Files:** `database.py`、classification models/service/repository/rules、MCP identity tool、`docs/i4-author-classification-design.md`、対応テスト。

- [ ] parserのheader保持とcap分類条件、v6 migration、trip優先、別board・類似名・異なるtripの回帰テストを書く。
- [ ] provider/board/exact name/evidenceを保持する別alias表を追加し、既存identity行・trip aliasを更新しない。
- [ ] capはtripがない観測でのみ適用し、完全一致と一致scopeをclassification fingerprintへ含める。
- [ ] migration、snapshot不変性、MCP input schemaを検証する。

### Task 3: 実データcopy acceptanceとcommit

**Files:** 必要に応じて設計・closeout文書のみ追加。

- [ ] 本番DBをSQLite Backup APIで一時workspaceへ複製し、integrity・foreign key・counts・既存snapshot/identityのbefore/afterを比較する。
- [ ] 指定213記事・28 thread・213 selected match run、partial coverage、cap aliasで分類とcurationをcopy上だけで実行する。
- [ ] pytest並列・直列、Ruff、mypy、サイズ検査、`git diff --check`を実行する。
- [ ] 指定ファイルだけcommitし、branchとSHAをTaskHub #321に報告する。
