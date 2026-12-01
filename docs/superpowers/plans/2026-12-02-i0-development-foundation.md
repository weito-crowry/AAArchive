# I0 初期開発環境・品質基盤 実装計画

> **実装方法:** `superpowers:executing-plans` を使い、ユーザー指定どおり単一エージェントで順次実施する。作業branchの変更は全受入確認後にまとめてcommitする。

**目標:** WindowsネイティブPython 3.14とuvを使う最小パッケージ・CLI・品質検査を整え、I0受入条件を再現可能にする。

**構成:** `src/aaarchive` に小さなライブラリとhelp/version CLIを置く。pytestの通常ケースはworker間で独立させ、サイズ検査は既定でGit indexのstage-0 blobを読み、任意のworktreeモードを用意する。

**技術:** Python 3.14、uv、Ruff、mypy strict、pytest、pytest-xdist、標準ライブラリSQLite/TOML。

**仕様:** `docs/roadmap.md` §2、`AGENTS.md` の開発環境・コードサイズ・テスト規約。

## 全体制約

- WindowsネイティブPython 3.14とuvを使い、依存は`pyproject.toml`と`uv.lock`で管理する。
- 通常テストはネットワークと実LLMを使わず、`-n auto`と`-n 0`の両方で実行する。
- `src/**`と`scripts/**`はUTF-8実バイト65,536以下かつ物理行1,500以下とする。
- `tests/**`は50,000 bytes以上をレビュー表示し、未承認100,000 bytes以上を不合格にする。
- DRAFT文書全体を承認済みと記録せず、CI、hook、I1以降の機能・物理DB schema・licenseを追加しない。

## レビュー重点

- stage-0内容とworktree内容、未stage変更・untrackedを混同しないこと。専用Git一時repoの回帰テストで確認する。
- UTF-8非ASCII、CRLF、空行込み物理行、上限ちょうどと1超過を区別する。サイズ境界テストで確認する。
- 例外は理由・対象・承認サイズに結び付け、承認サイズ超過で再レビュー失敗にする。許可・期限超過テストで確認する。
- SQLite/ファイルを各pytestテストの`tmp_path`内に置く。複数worker実行で各ケースのDB内容とパスの独立を確認する。
- HTML/DB等のデータfixtureはコードサイズ対象に含めない。追跡・サイズ対象のfixtureテストと`.gitignore`確認で確認する。

---

### Task 1: 最小Pythonプロジェクトと隔離テスト

**作成:** `pyproject.toml`, `uv.lock`, `.gitignore`, `src/aaarchive/__init__.py`, `src/aaarchive/cli.py`, `src/aaarchive/__main__.py`, `tests/test_cli.py`, `tests/test_worker_isolation.py`

**責務:** build/開発依存・lint/format/mypy/pytest設定、`aaarchive --help/--version`、fixtureとworkerごとの一時SQLite。

**生成する契約:** pytestの通常marker除外、serial等のmarker名、サイズ検査例外の`[[tool.aaarchive.code-size.exceptions]]`配置。

- [ ] 設定ファイルを先に整え、`uv sync --no-install-project`で開発依存を用意する。
- [ ] CLIのhelp/versionとworker隔離テストを書く。
- [ ] `uv run --no-sync pytest -n 0`でCLIの未実装を示すassertion failureを確認する。
- [ ] 最小package/CLIと設定を追加し、Python 3.14で`uv sync`する。
- [ ] `pytest -n 0`、Ruff、mypy strictを実行する。
- [ ] 複数workerを明示した隔離テストを実行し、worker別DBの独立を確認する。

### Task 2: Git index対応コードサイズ検査

**作成:** `scripts/check_code_size.py`, `tests/test_code_size.py`

**責務:** stage-0 blobを既定検査し、`--worktree`ではtracked/untrackedの現在内容を検査する。`--repo-root`でテスト用一時Git repoを指定できる。UTF-8実バイト、CRLFを含む物理行、source/test閾値、TOMLの明示的例外を報告する。

**消費する契約:** Task 1のpyproject内`[[tool.aaarchive.code-size.exceptions]]`。各例外は`path`と`reason`、`approved_bytes`を持ち、`src/**`/`scripts/**`なら`approved_lines`も持つ。

- [ ] stage/worktreeの違い、バイト/行の境界、UTF-8/CRLF、test review/hard threshold、例外、対象外データの回帰テストを先に書く。
- [ ] 専用一時Git repo上でテストを実行し、実装前に期待された失敗を確認する。
- [ ] 最小の検査関数とCLIを実装する。検査対象は`.py`のみとし、例外項目は理由・path・承認byte/line上限を必須にする。
- [ ] size regression、Ruff、mypy strictを実行する。

### Task 3: 開発手順・I0受入記録

**変更:** `README.md`

**責務:** Windowsセットアップ、開発検査、通常/serial/slow/e2eの意味と実際の起動方法、サイズ検査のstage/worktree入口、実測したI0受入証跡。

**消費する契約:** Task 1のuv/pytestコマンドとmarker、Task 2のサイズ検査CLI引数・出力。

- [ ] uv/Ruff/mypy/pytest/サイズ検査（`uv run python scripts/check_code_size.py [--worktree]`）/CLIの実行手順を記す。
- [ ] serial marker単独では直列化されないことと、`-n 0 -m serial`の実行方法を明記する。
- [ ] `git diff --check`と`.gitignore`の代表パスを確認し、DRAFT状態は維持する。
