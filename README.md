# AAArchive

AA作品の原作探索・収集・整理基盤。利用者は作品とまとめサイト等の情報源を指定し、原作スレッドの特定から整理済み作品データの作成までを可能な限り自動化する。小説、静的サイト、音声・映像等は整理済みデータを利用する下流成果物である。

## 現在の状態

設計初版（DRAFT）。I0のPythonパッケージ、最小CLI、品質検査は整備済み。AA作品を探索・取得・整理する製品機能は未実装。初期実証対象は「文化汚染（サブカル）なのは」。対象原作スレッドの確定、全話収録範囲、取得可能性は未検証。

## 開発環境

WindowsネイティブのPython 3.14とuvを使う。Pythonとuvを用意したPowerShellで、リポジトリのルートから実行する。

```powershell
py -3.14 --version
uv --version
uv sync --python 3.14
uv run aaarchive --help
uv run aaarchive --version
```

現在のCLIはhelp/versionのみを提供する。

## 品質検査

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -n auto
uv run pytest -n 0
uv run pytest -n 2 -v tests/test_worker_isolation.py
```

`-n auto`は検出したCPU数のworkerを使う。メモリに余裕がない環境では`-n 2`等を指定できる。通常テストはネットワークと実LLMを使わない。テストの一時ファイルとSQLiteは関数ごとの`tmp_path`に作り、workerやテスト間で共有しない。

`unit`と`integration`はテスト対象の責務を示す。`slow`、`e2e`、`serial`は実行特性を示し、通常のpytestからは除外する。slow/e2eは並列可能なテストをxdistで明示実行し、直列が必要なものだけ`serial`も付ける。

```powershell
uv run pytest -n auto -m "slow and not serial"
uv run pytest -n auto -m "e2e and not serial"
uv run pytest -n 0 -m serial
```

`serial` markerだけでは直列実行にならない。`-n 0`でpytest-xdistを無効にする。`e2e`テストを追加する場合は必要な環境と外部アクセスをそのテストの説明に記す。

## コードサイズ検査

```powershell
uv run python scripts/check_code_size.py
uv run python scripts/check_code_size.py --worktree
```

引数なしではGit indexのstage-0 blobを検査するため、未stage差分とuntrackedファイルは含めない。`--worktree`は追跡ファイルの現在内容と、ignoreされていないuntrackedファイルを検査する。どちらも`src/**`、`scripts/**`、`tests/**`にある`.py`だけが対象で、`.py`以外のAA原本、DB、fixture、生成物はサイズ判定に含めない。`--repo-root`で検査するGitリポジトリを指定できる。

製品・開発コードはUTF-8実バイト65,536以下かつ物理行1,500以下（空行・コメントを含む）。テストモジュールは50,000 bytes以上で責務レビューを表示し、100,000 bytes以上は明示承認がなければ不合格となる。例外は`pyproject.toml`に対象path、理由、承認byte上限を記録し、`src/**`/`scripts/**`には承認行数上限も記録する。承認上限を超えた場合は不合格となる。例外を追加する前に責務分割を検討する。

例外は対象ごとに記録する。次は記法の例であり、現状のリポジトリに例外はない。

```toml
[[tool.aaarchive.code-size.exceptions]]
path = "src/aaarchive/large_module.py"
reason = "承認理由を記録"
approved_bytes = 70000
approved_lines = 1600
```

テストモジュールの例外では`approved_bytes`を記録する。対象が承認サイズを超えると検査は不合格になり、再レビューが必要となる。

## I0受入記録

2026-12-02のWindows実環境（Python 3.14.10、uv 0.13.7）で確認した。

- `uv sync --python 3.14`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`: すべて終了コード0。mypyは7 source files。
- `uv run pytest -n auto`: 終了コード0、8 worker、24 passed。`uv run pytest -n 0`: 終了コード0、24 passed。
- `uv run pytest -n 2 -v tests/test_worker_isolation.py`: 終了コード0、gw0/gw1で12 passed。各テストが自身の`tmp_path`内に作ったSQLiteのみを確認。
- サイズ検査のstage-0と`--worktree`: 各終了コード0、7 Python filesを確認。回帰テストでstage済み/未stage/untracked、UTF-8、CRLF、境界、例外、対象外データを確認。
- `uv run aaarchive --help`と`--version`: 終了コード0、versionは`0.1.0`。
- `.gitignore`代表パス: `.venv`、秘密設定、原本/DB、workspace、生成物は除外。`tests/fixtures`内のHTML/DB fixtureと`.env.example`は追跡可能。
- `git diff --check`と`git diff --cached --check`: 終了コード0。

この記録はI0のローカル検証結果であり、設計文書のDRAFT状態を変更しない。

## 設計文書

- [要求仕様](docs/requirements.md)
- [基本アーキテクチャ](docs/architecture.md)
- [データモデル・入出力仕様](docs/data-model.md)
- [探索・照合・作品整理の詳細設計](docs/discovery-curation.md)
- [旧版機能の棚卸しと再構成](docs/legacy-functions.md)
- [実装計画・受入条件](docs/roadmap.md)
- [開発規約](AGENTS.md)

## 基本方針

Python / Windowsネイティブ / uv。サイト別アダプター、再利用可能な共通ライブラリ、CLIを先行する。初期構築でRuff、mypy、pytest-xdist、コードサイズ検査を整備する。原本、実作品データ、生成物、認証情報は公開Gitに含めない。

設計初版は実装契約の提案であり、未検証のサイト対応や実運用の完成を示すものではない。
