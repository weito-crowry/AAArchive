# AAArchive

AA作品の原作探索・収集・整理基盤。利用者は作品とまとめサイト等の情報源を指定し、原作スレッドの特定から整理済み作品データの作成までを可能な限り自動化する。小説、静的サイト、音声・映像等は整理済みデータを利用する下流成果物である。

## 現在の状態

設計文書はDRAFTのまま。I0/I1の品質基盤・原本取得に加え、I2-A/B/C/Dの共通解析モデル、SQLite v2、したらば/R401/FC2アダプター、解析CLIを実装した。I2の実サイト受入結果と未確認範囲は下記に記録する。初期実証対象は「文化汚染（サブカル）なのは」。対象原作スレッドの確定、全話収録範囲、作品整理は未実施。

## 開発環境

WindowsネイティブのPython 3.14とuvを使う。Pythonとuvを用意したPowerShellで、リポジトリのルートから実行する。

```powershell
py -3.14 --version
uv --version
uv sync --python 3.14
uv run aaarchive --help
uv run aaarchive --version
```

## CLI操作

すべての通常操作はJSONをstdoutへ出力し、診断をstderrへ分ける。help/versionは従来どおりテキストを出力する。成功（cache再利用を含む）は終了コード0、取得失敗・部分失敗・対象なしは1、引数不正は2。

```powershell
# workspaceを作成し状態を確認
uv run aaarchive project init --workspace .\workspace --name "文化汚染（サブカル）なのは"
uv run aaarchive project status --workspace .\workspace

# 情報源seedを登録
uv run aaarchive source add --workspace .\workspace https://example.com/index --kind aggregator_index

# URL取得、同じURLのcacheを無視した再取得、ローカル原本の取込
uv run aaarchive acquire --workspace .\workspace https://example.com/index
uv run aaarchive acquire --workspace .\workspace https://example.com/index --refresh
uv run aaarchive acquire --workspace .\workspace --file .\saved-index.html --source-url https://example.com/index

# fetch IDの保存HTMLからリンク抽出し、条件を指定して順次取得
uv run aaarchive links --workspace .\workspace --fetch-id 1 --include-text "第[0-9]+話" --limit 50
uv run aaarchive acquire --workspace .\workspace --links-from 1 --include-url "/story/" --same-host --limit 50

# 既存workspaceを明示的にv2へ移行し、利用可能adapterを確認
uv run aaarchive project migrate --workspace .\workspace
uv run aaarchive adapters list

# 保存済みfetchを解析し、結果をページングして読む
uv run aaarchive parse --workspace .\workspace --fetch-id 1
uv run aaarchive parse --workspace .\workspace --fetch-id 2 --kind aggregator_article --adapter fc2_yarucha --refresh
uv run aaarchive parsed list --workspace .\workspace --fetch-id 2 --limit 20 --offset 0
uv run aaarchive parsed show --workspace .\workspace --parse-id 1 --limit 20 --offset 0
uv run aaarchive parsed show --workspace .\workspace --parse-id 1 --limit 20 --offset 0 --include-body
```

`project init`以外は既存workspaceを要求する。`source add`はHTTP(S) URLを登録するが、自動巡回や取得は行わない。URLはfragmentを正規化時に取り除きqueryを保持する。HTTP(S)以外、userinfo付き、authority内に空白があるURLは入力エラーとして扱う。HTTP cacheは同じ正規化URLの最後の成功を使い、`--refresh`はHTTP要求を再実行する。取得原本はContent-Encoding展開後の本文バイト列をSHA-256で識別し、`raw/<sha256>.bin`へ一度だけ書く。内容が変わった再取得も前の原本を保持する。

I2で新規作成するworkspaceはSQLite v2。既存v1は`project migrate`で明示移行する。v2への移行は解析用テーブルを追加し、I1のfetch記録・raw artifactを保持する。v2に対する再実行は変更なし、未知versionは拒否する。既存データが重要な場合は、移行前にSQLiteのbackup APIでDBを別ファイルへ保存し、移行後に`project status`と必要なfetch/原本を確認する。サイト解析は保存済みfetchだけを読み、HTTP再取得は行わない。

`parse`はfetch URLに対応するadapterを選び、`--kind`/`--adapter`で明示指定できる。`--refresh`は原本を再取得せず新しいparse観測を作る。同条件の成功結果は再利用し、部分/失敗結果や異なるadapter revisionは別parseとして保持する。`parsed list`と`parsed show`は`--limit`/`--offset`でページングする。本文は既定で省略され、`parsed show --include-body`で要求したページ分だけ返す。parseのpartial/failed/unsupported、結果なしは終了コード1、入力不正は2。adapter一覧と成功/再利用済みparse、通常のread操作は0を返す。

ローカル取込は`--source-url`指定時に限り、そのURLの最後の成功と同一バイト列なら前のfetch結果を再利用する。URLを指定しない取込は毎回の観測をfetch recordに残し、原本ファイル自体は同じSHA-256で共有する。`--refresh`はローカル取込のcache再利用も無効にする。

`links`はアンカーの出現順、表示文字列、解決URL、未解決理由を返す。HTMLのBOM、HTTP charset、meta charset、UTF-8、検出charsetの順に損失のない復号を試し、`<base href>`と取得最終URLを使って相対リンクを解決する。解決できない相対リンクやHTTP(S)以外のリンクは候補として返すが取得しない。include条件は同じ種別内ではOR、URL条件とtext条件の間はANDで評価し、excludeは該当候補を除外する。Python正規表現は大文字小文字を区別する。取得候補はfragment除去後のURLで重複排除し、表示用`links`は重複出現を保持する。`--same-host`は元ページのhostnameとの一致を条件とする。

一括取得は候補を順番に処理し、失敗後も続ける。成功/再利用/失敗件数をJSONに含め、部分失敗は終了コード1となる。フィルタ後に対象がない場合も`no_targets`として終了コード1を返す。HTTP取得はtimeout 20秒、最大3回、同一host+portへ1秒間隔、展開後本文32 MiB、redirect 10回を初期値とする。Retry-Afterは最大30秒まで尊重し、それを超える値は待機せず失敗記録を返す。206は部分原本として拒否する。HTTP応答ヘッダー全体・Cookieは保存せず、必要なContent-Typeとcharsetのみ取得記録に残す。

## I1受入記録

2026-12-02のWindows実環境（Python 3.14.10、uv 0.13.7）で、`codex/aaarchive-i1-acquisition`上のI1-A/B/Cを確認した。

- `uv sync --python 3.14`: 終了コード0。HTTPX 0.29.0、Beautiful Soup 4.15.0、charset-normalizer 3.5.3を同期。
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`: 各終了コード0。mypyは19 source files。
- `uv run pytest -n auto`: 終了コード0、8 worker、62 passed。`uv run pytest -n 0`: 終了コード0、62 passed。`uv run pytest -n 2 -v tests/test_worker_isolation.py`: 終了コード0、2 worker、12 passed。
- `uv run python scripts/check_code_size.py --worktree`: 終了コード0、19 Python filesを確認。stage-0検査もcommit前に実行する。
- 実CLI entry pointで`project init`、`source add`、`acquire --file`、`links`、`project status`を実行。JSON出力、Unicode workspace、hash、取得後リンク表示を確認。各コマンドの終了コード0、stderrは空。
- `.gitignore`: `workspace/`以下のSQLite本体、WAL/SHM/journal、`raw/`、`exports/`、`reports/`が無視対象となることを`git check-ignore --no-index -v`で確認。
- 公開ページsmoke: 隔離したtemp workspaceで`https://example.com/`と`https://www.iana.org/domains/reserved`をHTTP取得後、保存済み本文に`links`を実行。両方HTTP 200、終了コード0、原本hash/サイズを登録。前者577 bytes・SHA-256 `25ddf2c883e0d1958ea971d279a7e4f0fd446724ee3db7db19dadabd4a62e484`・0 links、後者11,009 bytes・SHA-256 `8ad94dccca7e95dba690cbe380960e923b4ff1e5196b045fa90fdab0905996d5`・60 links。実原本はGit外のtemp workspaceに保存。

自動テストはfake HTTP transportと一時workspaceを使い、実サイトsmokeとは分離した。取得、cache/refresh、非成功/206、retry、redirectとhost間隔、切断、サイズ上限、DB登録失敗、破損原本、Unicode/移動、文字コード、base URL、フィルタ、重複、一括部分失敗、CLI JSON/終了コードを含む。`git diff --check`、commit後のstage-0/作業ツリー検査結果は最終報告に示す。

## I2受入記録

2026-12-02のWindows実環境（Python 3.14.10）で確認した。実HTML・DBはcheckout内のignore対象`workspace/i2-site-smoke-*`にだけ保存し、Gitには含めない。

- `project migrate`をI1から作成したv1 workspaceで実行し、終了コード0、schema v2を確認。移行後もfetch 4件、4原本のDB hash・size・`raw/<sha256>.bin`相対pathが保持され、各ファイルの再計算SHA-256も一致した。
- 利用者指定seed `https://rss.r401.net/yaruo/categories/15204`をI1経路で取得（fetch 1、HTTP 200、42,788 bytes、SHA-256 `2398091fb8d3c96e4b5942f6d46ff02942c8faee604357be145459a4957033e3`）。実ページは「文化汚染(サブカル)なのは」のカテゴリ目次で、32記事を抽出した。リンク先`http://yarucha.blog.fc2.com/blog-entry-1015.html`は「魔道砲兵 サブカルなのは EC 01」で、話数候補`EC 01`を確認。category見出し`.item-cat`は記事項目として数えない。
- 上記リンク先をI1経路で取得（fetch 2、HTTP 200、143,279 bytes、SHA-256 `cb5d695251d68b9e4c28c991e5c9b6a78082741086a98a6d8a55fb19c582ae5b`）。記事selectorから89件の掲載投稿境界を抽出した。88番目の番号15は次の本文`dd`がなく、番号を補正せず`listed_post_body_missing`診断を付けたpartialとして保存。記事から原作スレッドURLは見つからず、原作対応は未確認。目次から記事が取得・解析できたため代替候補1012は取得していない。
- したらば過去ログ`https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1405436444/`をI1経路で取得（fetch 3、HTTP 200、570,257 bytes、SHA-256 `9aa051b5a1d90edc1af8d99075aac5ec214a3f0a1b4b5da09cb08b226eadf107`、EUC-JP）。thread parseは1,000投稿、status succeeded。最初の保存投稿について番号・名前/trip/email・日時・uid・本文の全フィールドを保存原本からの再解析とSQLite readbackで照合し、全件一致した。掲示板一覧`https://jbbs.shitaraba.net/otaku/12368/`（fetch 4、HTTP 200、186,720 bytes、SHA-256 `471df14ad7819ef85ae52f34d77ea7a7e12d21b0dff98aef98fc9a20ea6ba3ba`）は341スレッド候補、status succeeded。これらのしたらばデータと対象記事の関連は確認していない。
- adapter revisionを更新したR401再解析は32件、終了コード0。直後の同条件実行は同じparse IDを再利用し、終了コード0。前revisionのparse観測も保持。
- `uv sync --python 3.14`、`ruff check .`、`ruff format --check .`、`mypy`は終了コード0（37 source files）。`pytest -n auto`は8 workerで90 passed、`pytest -n 0`は90 passed。I2関連6モジュールの直列回帰は26 passed。コードサイズ検査はworktreeとstage-0をそれぞれ37 Python files確認し、全ファイルが規約内。`git diff --check`と`git diff --cached --check`は終了コード0。
- 旧aa-matome-toolsは読み取り専用で参照したが、確認できた保存HTMLはまとめ側であり、したらば原本HTMLはなかった。したらば解析は上記ライブ取得原本で確認した。実本文はこのREADME・fixture・公開Gitに含めない。

この記録はI2の実装・観測範囲を表す。設計文書はDRAFTのままであり、したらばログと記事の作品・原作対応、全話範囲、原作スレッド確定はI2の受入結果に含めない。

I1の小さな詳細判断（正規表現の組合せ、same-host基準、未解決候補、対象なしの終了コード、Retry-After上限、source URLなしローカル取込のcache扱い）は上記CLI操作節に記録した。設計詳細は[DRAFTのI1取得・永続化設計](docs/i1-acquisition-design.md)を参照する。このREADMEの運用・受入記録は設計文書の承認状態を変更しない。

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
- [I1原本取得・永続化設計（DRAFT）](docs/i1-acquisition-design.md)
- [I2サイト解析・共通投稿モデル設計（DRAFT）](docs/i2-site-parsing-design.md)
- [探索・照合・作品整理の詳細設計](docs/discovery-curation.md)
- [旧版機能の棚卸しと再構成](docs/legacy-functions.md)
- [実装計画・受入条件](docs/roadmap.md)
- [開発規約](AGENTS.md)

## 基本方針

Python / Windowsネイティブ / uv。サイト別アダプター、再利用可能な共通ライブラリ、CLIを先行する。初期構築でRuff、mypy、pytest-xdist、コードサイズ検査を整備する。原本、実作品データ、生成物、認証情報は公開Gitに含めない。

設計初版は実装契約の提案であり、未検証のサイト対応や実運用の完成を示すものではない。
