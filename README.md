# AAArchive

AA作品の原作探索・収集・整理基盤。利用者は作品とまとめサイト等の情報源を指定し、原作スレッドの特定から整理済み作品データの作成までを可能な限り自動化する。小説、静的サイト、音声・映像等は整理済みデータを利用する下流成果物である。

## 現在の状態

設計文書全体はDRAFTのまま。I0/I1の品質基盤・原本取得、I2-A/B/C/Dの共通解析モデル、I3-A/Bの探索・照合サービスとMCP、I4-Aの決定的作者識別・分類snapshot、I4-Bの外部Agent意味分類task/result基盤、I5-Aの話構成・訂正/補足・採否管理基盤、I6-Aのread-only小説化データ出力を実装した。新規workspaceはschema v7を使う。I3-Cやる夫BOOK実運用のcloseoutは[記録](docs/i3-yaruobook-operational-closeout.md)、I4-Aの契約と隔離実証は[設計](docs/i4-author-classification-design.md)・[実証記録](docs/i4a-yaruobook-isolated-proof.md)、I4-Bの契約は[設計](docs/i4b-semantic-classification-design.md)、I5-Aの契約は[設計](docs/i5-curation-design.md)、I6-Aの契約と実作品隔離出力は[設計](docs/superpowers/specs/2026-12-07-i6a-novel-export-design.md)・[closeout](docs/i6a-novel-export-closeout.md)を参照する。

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

# 既存workspaceを明示的に最新schemaへ移行し、利用可能adapterを確認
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

新規workspaceはSQLite schema v7。既存v1〜v6は`project migrate`でv7へ明示移行する。v4 migrationはI1/I2/I3を保持してI4-A表を追加し、v5 migrationはsemantic task/result表、v6 migrationはI5-A curation snapshot/episode/item/revision表、v7 migrationはboard scope付きしたらば正式cap alias表を加算する。移行は原本を再取得せず、最新versionへの再実行は変更なし、未知versionは拒否する。既存データが重要な場合は移行前にSQLite backup APIで別ファイルへ保存し、移行後に`project status`と必要なfetch/原本を確認する。サイト解析は保存済みfetchだけを読み、HTTP再取得は行わない。2026-12-02のI2受入記録にあるschema v2は当時の履歴であり、現在の契約はv7。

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

## I3-A/B 実装契約とMCP接続

I3は[ChatGPT主導探索・照合設計（DRAFT）](docs/i3-agent-discovery-design.md)の方針を優先し、ChatGPTがWeb探索・取得対象選択・原作特定を主導する。AAArchiveは保存済み情報の検索、明示URLの取得・解析、決定的な投稿照合、候補と判断履歴の保存を行う。独自LLM呼出し、自律探索器、汎用Web検索API、Workflow、GUIは含めない。

- schema v3で追加した候補URL・根拠・調査状態、`MatchRun`、投稿ごとの`MatchCandidate`、revision付き`MatchDecision`をv4でも保持する。v4はauthor identity、分類run、投稿分類軸、掲載行とcandidate/observation逆参照を追加する。v1/v2/v3からの移行は明示操作で行い、I1 fetch/raw artifactとI2 parse/observationを保持する。
- `DiscoveryService`は保存済みboard/thread/post observationとlisted postを、件数・offset付きで検索する。title、board、thread key、レス番号、trip、uid、原作日時、本文文字列をフィルタに使い、検索結果はparse IDと永続観測IDの参照を返す。本文サンプルは短く、原文のAA空白は保持する。
- `match_article`は1記事と最大20件のthread parseを決定的に比較する。候補索引は元番号、本文完全一致・NFC/改行一致、日時+trip、日時+uidの和集合を使い、候補group内の全観測を従来どおり比較する。完全一致と限定正規化を別証拠で記録し、空/欠落/削除、短文、メタ矛盾、曖昧・不一致を区別する。弱い証拠だけでは`matched`にしない。同じthread/postの再観測を別候補へ重複させず、partial parseも利用する。ChatGPT/人間の採用・棄却・保留は機械判定と分離して追記し、以前の判断を上書きしない。`match_get`は各根拠のparse IDとページoffsetを返すため、必要な原文は`parsed_get`で該当位置だけ取得できる。
- `match_articles`は明示された記事parse IDを最大10件、thread parse候補poolを最大50件受け取り、本文を読まず各parse内の全投稿日時から範囲を作る。`YYYY/MM/DD(曜日) HH:MM:SS`だけを厳密に解釈し、曜日と実日付も照合する。記事側日時の欠落・未対応形式は`article_datetime_missing`/`article_datetime_unparseable`等の理由で`held`にする。thread側の欠落・未対応日時は`thread_datetime_missing_conservative_include`/`thread_datetime_unparseable_conservative_include`等を個別に示し、候補から除外しない。完全な日時範囲が重なるparseを選び、20件を超える場合や候補なしも理由付き`held`として返す。記事ごとに既存`match_article`を順次呼び出し、成功runは個別に保存・再利用する。失敗した記事があっても後続記事を処理する。自動取得、採用、分類は行わない。
- MCPツールはI3の取得・解析・探索・照合、I4-A/Bの分類、I5-Aのcuration操作、I6-Aのrevision固定小説化データ読取を提供する。現在は計41 tools。I4-A分類は最大thread parse 50件、article parse/run 200件、I4-B task作成/結果提出は各20件。I5-Aはcuration snapshot作成、episode/candidate/review/projection閲覧、revision付き最大200操作のatomic batchを提供し、通常応答から本文を省く。各工程は独立したservice/repositoryを使う。
- MCPのworkspaceは`AAARCHIVE_WORKSPACE_ROOTS`で明示したroot本体と直下workspaceから登録する。rootを既存I2 workspace自身に指定する方法と、親rootにworkspaceを置く方法を使える。呼出側は返されたproject IDだけを渡し、任意path読取りやコマンド実行はできない。
- `acquire_parse`は明示したHTTP(S) URLを順次最大2件取得し、I1のcache・retry・サイズ/redirect制限を使う。MCP経路ではloopback/private/link-local等の宛先とredirect先を拒否する。HTTP失敗、partial parse、unsupported parseを個別に返す。
- 応答は60 KiB以下。検索ページは最大50件、候補一覧は最大10件、照合ページは最大20件。`match_articles`の上限は記事parse 10件、候補pool 50件、記事ごとの照合候補20件。取得原本の本文は既定で省略し、`parsed_get`で明示取得する。本文chunkは要求最大12,000文字（既定4,000文字）で、offset・次offset・全長・省略状態を返す。I6-Aの`novel_episode_page`はincluded投稿を話順でまとめ、60 KiB以下の応答で継続offsetとrevisionを返す。
- I4-Bは作成/提出最大20件、task取得最大10 ID、context前後各0–5（既定2）、inline本文は各context最大1,000文字。60 KiBを超えないようUTF-8 JSON全体を計測し、ページのtask数または本文chunk長を明示的に減らして次offsetを返す。さらに必要な本文はtaskの`parsed_get_reference`/`next_parsed_get_reference`（`limit=1`）から取得する。resultはtaskごとimmutableで、同一result再送のみ再利用される。

### ローカル起動とプロトコル確認

Windows PowerShellで許可workspace rootとローカルBearer tokenを環境変数に設定し、loopbackサーバーを起動する。既定bindは`127.0.0.1`、既定portは`8765`。`--port`または`AAARCHIVE_MCP_PORT`で変更できる。host設定はloopbackに限定される。2026-12-02の確認時点では固定port候補`8766`（AAArchive）と`8791`（tunnel-client health）がloopbackでbind可能だった。

このcheckoutのI2実証workspaceはGit管理外の`workspace/i2-site-smoke-mx51n02esnef1n`で、read-only確認したDBはschema v2。元データをそのまま使わず、サーバー停止中にcheckout内へコピーしてからv3へ移行する。

```powershell
$sourceWorkspace = (Resolve-Path -LiteralPath .\workspace\i2-site-smoke-mx51n02esnef1n).Path
$copyWorkspace = Join-Path (Get-Location) 'workspace\i3-agent-discovery-v3'
if (Test-Path -LiteralPath $copyWorkspace) { throw 'Choose a new copy workspace path; the existing path will not be overwritten.' }
New-Item -ItemType Directory -Path $copyWorkspace | Out-Null
Get-ChildItem -LiteralPath $sourceWorkspace -Force | Copy-Item -Destination $copyWorkspace -Recurse
uv run aaarchive project migrate --workspace $copyWorkspace
uv run aaarchive project status --workspace $copyWorkspace
```

このコピーを登録し、別のPowerShellでMCPを起動する。`AAARCHIVE_MCP_OAUTH_*`環境変数はBearer方式では設定しない。

```powershell
$env:AAARCHIVE_WORKSPACE_ROOTS = $copyWorkspace
$env:AAARCHIVE_MCP_PORT = '8766'
$env:AAARCHIVE_MCP_TOKEN = '<ローカルで管理するBearer token>'
uv run aaarchive mcp serve --host 127.0.0.1 --port 8766
```

`AAARCHIVE_WORKSPACE_ROOTS`には複数rootを`;`区切りで指定できる。rootの直下に新規作品を作る場合は`project_list`で返る`root_id`を`project_create`へ渡す。

別のPowerShellから同じloopback portとローカルBearer tokenを安全な環境変数源から設定してhealthとMCPプロトコルを確認する。smoke scriptは公式Python SDKのclientでinitialize、`tools/list`、`describe`の`tools/call`を行い、token自体は出力しない。

```powershell
Invoke-RestMethod http://127.0.0.1:8766/health
$env:AAARCHIVE_MCP_PORT = '8766'
uv run python scripts/mcp_smoke.py
```

### 既存Secure MCP Tunnel経由のChatGPT接続

固定BearerはローカルSDK smokeに限らず、既存Secure MCP TunnelがMCP要求へAuthorization headerを注入する用途にも使える。読み取り専用で確認したTaskHubの実装は、tunnel-clientの`mcp.extra_headers`と起動probe用`mcp.discovery_extra_headers`の両方に`env:`参照を設定している。ChatGPT側の接続認証を「No authentication」にし、認証済みtunnel-clientがAAArchiveのローカルMCPへ`Authorization: Bearer ...`を付ける構成では独自OAuth発行元は不要。

トンネルは既存のOpenAI `tunnel_id`と実行用API key（runtime key）を使う。Tunnel IDはChatGPT workspaceに関連付け済みで、runtime key principalにTunnels Read + Use権限が必要。トークンやキーはprofile YAML・argv・ログへ書かず、process環境の`env:`参照で渡す。以下は未使用profile名`aaarchive`でローカルprofileを作る例であり、`init`はprofileをローカルに保存するだけ。既存Tunnelの作成・変更は行わない。profile名が既に存在する場合は別名を選び、`--force`を付けない。

```powershell
$tunnelClient = (Get-Command tunnel-client.exe -ErrorAction Stop).Source
$profileDirectory = Join-Path $env:APPDATA 'tunnel-client'
& $tunnelClient init `
  --sample sample_mcp_remote_no_auth `
  --profile aaarchive `
  --profile-dir $profileDirectory `
  --tunnel-id '<既存の利用可能なTunnel ID>' `
  --mcp-server-url 'http://127.0.0.1:8766/mcp' `
  --health-listen-addr '127.0.0.1:8791' `
  --control-plane-api-key-ref 'env:CONTROL_PLANE_API_KEY'
```

Tunnelの実行shellでは、サーバーprocessに設定したのと同じBearerを`AAARCHIVE_TUNNEL_AUTHORIZATION`へ安全なprocess環境経由で設定する。profileの`mcp`設定に次の環境変数参照を加えるか、下記のCLI flagsで渡す。OAuth discoveryを無効にしてもstartup initialize probeは行われるため、通常要求とprobeの両方にheaderを設定する。

```yaml
mcp:
  oauth_discovery: disabled
  extra_headers:
    Authorization: "env:AAARCHIVE_TUNNEL_AUTHORIZATION"
  discovery_extra_headers:
    Authorization: "env:AAARCHIVE_TUNNEL_AUTHORIZATION"
```

```powershell
$env:AAARCHIVE_TUNNEL_AUTHORIZATION = 'Bearer <AAARCHIVE_MCP_TOKENと同じ値>'
$tunnelArguments = @(
  '--profile', 'aaarchive',
  '--profile-dir', $profileDirectory,
  '--mcp.extra-headers', 'Authorization: env:AAARCHIVE_TUNNEL_AUTHORIZATION',
  '--mcp.discovery-extra-headers', 'Authorization: env:AAARCHIVE_TUNNEL_AUTHORIZATION',
  '--mcp.oauth-discovery=disabled'
)
& $tunnelClient doctor @tunnelArguments
if ($LASTEXITCODE -ne 0) { throw 'tunnel-client doctor failed.' }
& $tunnelClient run @tunnelArguments
```

TunnelがreadyになったらChatGPT webのPluginsから「Add custom MCP server」を選び、ConnectionでTunnelを選択して同じ既存Tunnelを指定する。Authenticationは「No authentication」、risk warningを確認して作成し、tool一覧と`describe`または`project_list`を確認する。接続を作成できるプランとworkspace権限が必要で、画面にPluginsがない場合はworkspace管理者へ`Create plugins with MCPs`権限を確認する。既存のTaskHub専用Tunnel profileをAAArchive向けに上書き・再pointしない。同じTunnel IDで別runtimeを同時起動する場合は、そのTunnelで許可されたchannel/runtime構成を先に確認する。

この接続手順は2026-12-02時点のTaskHub手順・起動scriptを読み取り専用で確認し、インストール済み`tunnel-client` v0.0.21の`--help`でheader flagsを照合したもの。TaskHubのTunnel ID・profile・キー、AAArchive用profile、ChatGPT登録は参照・変更・作成しておらず、接続smokeも未実施。接続方式の公式説明は[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)、[ChatGPT custom MCP接続手順](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)、[tunnel-client configuration](https://github.com/openai/tunnel-client/blob/master/docs/configuration.md)を参照する。

MCP経路の公開URL検査は各HTTP要求とredirect前にDNS結果を検証するが、そのIPをHTTP接続へpinせず、検査と接続の間のDNS変更までは防がない。HTTP clientは環境proxy設定を利用できるため、proxy側で名前解決される場合はローカル検査結果と接続先が一致しない可能性がある。この検査を完全なDNS rebinding/proxy境界とは扱わず、MCPはloopbackへbindし、実利用では認証済み既存Secure MCP Tunnelを使う。取得対象はChatGPTが明示選択した公開HTTP(S) URLに限定する。

### I3-A/B ローカル受入結果と当時の残件

2026-12-02のWindows Python 3.14.10 / uv 0.13.7で確認した。

- `uv sync --python 3.14`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`: 終了コード0。Ruffは68 files、mypyは55 source filesを確認。
- `uv run pytest -n auto`: 終了コード0、8 workers、116 passed。`uv run pytest -n 0`: 終了コード0、116 passed。3件の追加回帰が同一trip候補爆発、単独メタヒント、候補URL variantと明示状態保持を確認する。
- 1000件の同一trip原作投稿と89掲載投稿を照合し、candidate group 89件・正しいmatched 89件を確認。trip/UID/日時の単独一致は候補化せず、同番号・本文一致・複数メタ一致による候補と既存の矛盾判定を維持する。
- MCP SDK clientによる架空fixtureの取得→解析→parse絞込検索→ページング/状態フィルタ付き照合→判断保存、URL variantの取得状態更新、partial単独/混在集計、認証、workspace境界、本文chunk、応答上限を含む回帰を確認。外部サイトやLLMへの通信は使わない。
- `uv run python scripts/check_code_size.py --worktree`とstage-0検査は終了コード0、各55 Python files。`git diff --check`と`git diff --cached --check`も終了コード0。
- 2026-12-02時点で`tunnel-client` v0.0.21のsample一覧とhelpをread-only確認し、`sample_mcp_remote_no_auth`、MCP runtime/discovery headerの環境変数参照、OAuth discovery無効化の引数を確認。TaskHubの既存profile手順でもBearer header注入方式を確認し、既存Tunnel ID/profile/key、Tunnel、ChatGPT接続は参照・変更・作成していない。
- 2026-12-02時点のloopback smokeは`tools/list` 17件、schema v3だった。I4-A追加前の履歴として残す。現在のschema/tool数とI3-C実運用結果はこのREADME冒頭、[I3 closeout](docs/i3-yaruobook-operational-closeout.md)、I4-A節を参照。
- Secure MCP TunnelでBearerをMCP runtime/discoveryへ渡す手順を当時記録した。TunnelとChatGPTからの実tool call、実サイトI3-C探索はその時点では未実施だったが、その後のI3-C実運用closeoutは別記録に確認済み。設計文書全体はDRAFTのまま。

## I3-C やる夫BOOK実運用 closeout

ChatGPTが実運用MCPから原作thread 25件・26,987投稿とまとめarticle 120件・8,437掲載投稿を取得・解析し、全8,437掲載行をmatched、記事単位ambiguous/unmatchedを0で確認した。部分文字列trip検索件数と掲載件数の差を未掲載数とはみなさない。採用run、partial原作parse、集計制約は[closeout記録](docs/i3-yaruobook-operational-closeout.md)を参照。

## I4-A 作者識別・分類snapshot

schema v4で導入した不変の決定的snapshotをv5でも維持する。明示指定parse/run・exact trip aliasを使い、stable post IDごとに原作観測をまとめ、複数記事掲載を別 occurrence として保持する。作者判定、掲載状態、根拠付きの暫定作品所属、投稿種別、採否は独立し、UID単独から作者を確定しない。I3判断や原本を更新せず、同一入力fingerprintを再利用する。

実作品DBをSQLite backup APIで隔離複製し、v3→v4 migration後に明示された25 thread parse、120 article parse、120 selected match runでsnapshotを作成した。原本DB/raw、稼働サービスは変更していない。作者・掲載・保留集計とparse150由来のpartial状態は[I4-A実証記録](docs/i4a-yaruobook-isolated-proof.md)に記録する。I4-Bは外部Agent構造化分類、I5は話構成・訂正/補足・採否・exportを扱う。

I1の小さな詳細判断（正規表現の組合せ、same-host基準、未解決候補、対象なしの終了コード、Retry-After上限、source URLなしローカル取込のcache扱い）は上記CLI操作節に記録した。設計詳細は[DRAFTのI1取得・永続化設計](docs/i1-acquisition-design.md)を参照する。このREADMEの運用・受入記録は設計文書の承認状態を変更しない。

## I4-B 外部Agent意味分類task/result

schema v5では、選択したI4-A classification run/postを入力に、不変のsemantic taskと外部Agentが提出する不変resultを保存する。本文はDBに複製せず、選択代表観測と同じthread parseからordinal順に前後各2投稿（設定0–5）を本文digest・観測参照付きで取得時に組み立てる。taskにはI4-Aの作者/掲載/暫定作品所属/種別/採否・根拠・集計と作品名を含める。分類resultは作品所属と投稿種別を独立して持ち、I4-A値や作者/掲載/採否を上書きしない。再送は同じfingerprintなら再利用し、異なる内容による上書きは拒否する。LLM呼出し、scheduler、episode構成、採否/exportは行わない。

MCPは`semantic_task_create`（最大20 post ID、同条件再利用）、`semantic_tasks`（run内filter/page）、`semantic_task_get`（最大10 task ID、本文+文脈+I4-A根拠）、`semantic_results_submit`（最大20 result、検証後一括保存）、`semantic_results`を提供する。`semantic_tasks`のactor/listing filterはI4-A snapshot、work/kind filterは提出済みsemantic resultを対象とし、`result_status`で未提出pendingとunknownを含む提出済みを分ける。応答は60 KiBまで。task一覧に本文はなく、task詳細はUTF-8応答サイズを計測し、必要時に本文chunkを縮めて明示的に次offsetを返す。長文は各文脈投稿の`parsed_get_reference`または`next_parsed_get_reference`を使う（`limit=1`、`offset=ordinal-1`、`body_offset`指定）。task作成、結果提出の例:

```json
{
  "project_id": "<project-id>",
  "classification_run_id": 1,
  "classification_post_ids": [1001, 1002],
  "context_window": 2,
  "agent_profile": "external-agent-v1"
}
```

```json
{
  "project_id": "<project-id>",
  "classification_run_id": 1,
  "results": [
    {
      "task_id": 1,
      "task_fingerprint": "<64-char-task-fingerprint>",
      "work_belonging": "target",
      "work_reason": "対象作品の文脈に続く本編投稿である。",
      "post_kind": "main",
      "kind_reason": "本文が物語の進行を担う。",
      "evidence_refs": [
        {"parse_id": 1, "ordinal": 12, "post_observation_id": 12}
      ],
      "actor_label": "external-agent",
      "agent_profile": "external-agent-v1",
      "confidence": "medium"
    }
  ]
}
```

分類値は`work_belonging=target|other_work|unrelated|unknown`、`post_kind=main|title|bonus|correction|setting|notice|chat|reader|unknown`。未掲載は雑談・除外を意味せず、掲載済みもmainを意味しない。Agentの実名/modelが分からない場合は記録しない。resultはtaskごと1件で、異なる判断は異なるagent profile/context/rubric条件の別taskとして保持する。構造検証は分類内容の正しさを保証しない。

## I5-A 話構成・訂正・採否管理

schema v6以降のcurationは、指定したI4-A run、同run内の選択semantic result IDs、順序根拠付き記事parse列から再利用可能なcuration snapshotを作る。分類・curationのarticle入力上限はschema v7で共通1,000件とし、ページングと60 KiB応答上限は維持する。1記事を1 episodeの暫定seedとし、掲載行は記事内の掲載順で別occurrenceとして保持する。未照合/held行と未掲載対象作者候補も本文を複製せず参照として残す。記事順は取得ID順から推定せず、保存済み目次・Agent指定・仮順・不明を区別する。入力が同じなら既存revisionを維持したままsnapshotを再利用する。

`curation_apply`は期待revision付きの最大200操作を一括検証・保存する。記事単位の一括採否、話の作成/統合/分割/順序変更、投稿の移動/並替/追加/除外、本文/補足section、Unicode code point span、訂正/補足/重複/導入参照、post単位author overrideを扱う。採否と役割・sectionは別軸。revisionは最大10,000 item IDを対象とするbulk操作を受け、同じrequestの再送は冪等、古いrevisionは拒否する。I4-A判定とoverlayは両方表示し、原作本文は不変。訂正適用後の本文はprojectionで読み出せる。I6-Aは指定revisionをread-onlyでexportする。

MCPは上記に加えて`curation_reviews`で訂正・補足・重複・導入参照とpost限定author overrideのpending/applied/rejected/active/superseded/stale状態を検索できる。candidate/review一覧は本文を省略する。I5-Aは計10 MCP toolsを追加する。MCPとCLIは60 KiB応答上限、最大100件のページ、本文chunk最大12,000 Unicode文字を使う。隔離実作品のmigration/seed/edit受入は[証跡](docs/i5a-yaruobook-isolated-proof.md)を参照。CLIの主な入口:

```powershell
uv run aaarchive curation create --workspace .\workspace --input-json .\curation-input.json
uv run aaarchive curation list --workspace .\workspace --limit 50 --offset 0
uv run aaarchive curation get --workspace .\workspace --curation-run-id 1
uv run aaarchive curation episodes --workspace .\workspace --curation-run-id 1 --limit 100
uv run aaarchive curation candidates --workspace .\workspace --curation-run-id 1 --listing-status not_listed
uv run aaarchive curation reviews --workspace .\workspace --curation-run-id 1 --status stale
uv run aaarchive curation apply --workspace .\workspace --input-json .\curation-edits.json
uv run aaarchive curation projection --workspace .\workspace --curation-run-id 1 --episode-id 1
uv run aaarchive curation progress --workspace .\workspace --curation-run-id 1
uv run aaarchive curation export --workspace .\workspace --curation-run-id 1 --expected-revision 160 --output .\workspace\exports\novel-run1-rev160
```

`curation-input.json`は明示した全article parseについて`parse_id`、`order_state`、`order_source`、`evidence`、必要なら`aggregate_index_entry_id`を指定する。`saved_index`はDB内の同一projectにある目次entryと記事URLを検証する。`order_state=unknown`はepisode orderを未設定で保持する。`curation-edits.json`は`curation_run_id`、`expected_revision`、`actor_label`、`operations`を含める。operation契約、上限、stale診断は[I5-A設計](docs/i5-curation-design.md)を参照する。

I6-A exportは全active episodeに1つのmanifestとepisode順の`episode-NNNN.json`を作る。`--episode-id`を加えると1話だけを同じschemaで出力する。既存destinationは拒否し、included main/supplementだけを本文として含め、他状態は本文なし診断に残す。`source_status=partial`でも出力し、article coverage、order、held/pending/staleなどの状態を明記する。MCPの`novel_episode_page`は`expected_revision`を必須とし、`next_cursor.item_offset`と`body_offset`を次の呼出しへ渡して1話を順序どおり再構成する。payload schema・境界条件・実作品隔離実証は[I6-A設計](docs/superpowers/specs/2026-12-07-i6a-novel-export-design.md)と[closeout](docs/i6a-novel-export-closeout.md)を参照する。

## やる夫BOOK（yaruobook.jp）I2 adapter

`yaruobook` adapter revision 1は、実ページで確認したWordPress query形式の`?p=<post id>`個別記事と`?cat=<category id>`カテゴリ一覧を解析する。記事identityはcanonical URLにある`p`値を優先し、canonicalがpretty permalinkでも取得URLまたは記事markupのWordPress post IDを利用する。記事タイトルは`.entry-title`、記事公開日時は`time[datetime]`から取得する。

個別記事は`#main`内の記事の`.entry-content`にある`dl > dt.author-res-dt`と直後の`dd.author-res`を掲載投稿として扱う。共通I2 header parserで元番号、名前、trip、日時表記、uidを抽出し、日時にtimezoneが明記されない場合はISO日時を補わない。`br`、NBSP、タブ、全角空白を含むAA本文は共通HTML text extractorの結果を保持する。`#comments`、sidebar、広告、記事外のカードは投稿にしない。本文欠落はレス番号を詰めずpartial診断として残す。

記事footerのカテゴリリンクと`relatedPosts*`の前後話・関連話リンクを`source_link_candidates`へ保存する。投稿本文内の引用リンクは記事候補にせず、原作thread候補は投稿本文外で既存したらばURL identityとして認識できた場合だけ記録する。カテゴリ一覧では`#main article.entry-card`の見出しと外側の`entry-card-wrap` URLを表示順に抽出する。リンクカードの元表示文字列と公開日表記を保持し、sidebarのカードは除外する。episode hintは明示した値を確認できない場合に推測しない。

### 保存原本による確認

2026-12-04、既存fetch `https://yaruobook.jp/?p=31639`（HTTP 200、UTF-8、945,274 bytes、SHA-256 `e876fd3df27342260111831da33c69091f26453554e74d98d478b4443a18205b`）を正本として、既存作品workspaceを変更せず隔離コピーで再解析した。記事タイトルは「やる夫はセカンドライフを送るようです　プロローグ」、`?p=31639`がcanonical URL、掲載投稿95件、番号11〜116、欠落body 0件、診断0件だった。95件すべてでheader・本文を保存原本と照合した。名前欄は0件、trip・日時表記・uidは各95件で観測でき、timezoneなしの日時からISO日時は作らない。番号は95件すべて異なり、範囲内の欠番`18, 30, 45, 51, 52, 68, 74, 82, 84, 94, 102`を補完せず保持する。記事ページのWordPressコメント3件は主記事の外側にあり、掲載投稿に含めない。記事に原作スレッドURLは見つからず、`original_thread_url`はnull。

記事中のカテゴリリンク`https://yaruobook.jp/?cat=591`を一覧候補として確認し、このURLだけをI1経路で同じ隔離workspaceへ取得した（HTTP 200、UTF-8、904,374 bytes、SHA-256 `7df2b3d9e55c4c3936f3fb31b2973cd98134cb7aa2c1c61c10a21ddbece9f152`）。カテゴリ見出しは「やる夫はセカンドライフを送るようです」、そのページの作品カード120件を順序どおり解析できた。記事にはカテゴリリンクがあり、tagリンクは観測できなかった。記事上には次話`https://yaruobook.jp/?p=31640`、第2話`https://yaruobook.jp/?p=31641`、第3話`https://yaruobook.jp/?p=31677`、番外編`https://yaruobook.jp/?p=31678`へのリンクもあった。これらは候補リンクとして保持し、作品・原作対応や一覧全体の完全性は確定していない。

実保存HTML、AA本文、SQLite workspaceはGitに含めず、回帰テストは架空fixtureを使う。隔離workspaceでの解析は記事95件とカテゴリ120件が`succeeded`、diagnostics 0。元workspaceのparse ID 1は`unsupported`のままであり、実作品workspaceへのparse書込みや原本再取得は行っていない。対応URLの判定はこの実証で確認したWordPress query形式に限る。記事・カテゴリの取得結果は原本時点の観測であり、Web上の現在状態や個別原作threadの探索結果ではない。

## やるやらブログ（yaruyarablog.blog.fc2.com）I2 adapter

`fc2_yaruyarablog` revision 1は、対象ホストの`/blog-entry-<記事番号>.html`だけを`aggregator_article`として認識する。記事タイトルに対応する`.entry`内の`.entry_text .aa`を対象に、`番号 名前：... 投稿日：...`行を投稿headerとして切り分ける。元レス番号、名前、trip、日時表記、ID、AA本文を保持し、レス番号の欠番は補完しない。スポンサーentry・コメント・sidebarは投稿やリンク候補に含めない。

`.page_navi`と`.relate_dl`からタイトルが同作品と一致する記事リンクを抽出し、`まとめ`は`related_index_candidate`、話数記事は`related_episode_candidate`として保存する。記事footerの`blog-category-<番号>.html`は`category_index_candidate`として保持する。カテゴリページ自体の解析はこの対応範囲に含めず、対象の保存ページに目次一覧はなかった。原作スレURLは、投稿本文外の同記事内リンクから既存したらばidentityとして認識できた場合だけ候補にする。

### 保存原本による確認

保存済みfetch 1（HTTP 200、UTF-8、315,993 bytes、SHA-256 `5dcd41189fd21bc574cce75f599d0d8fc37e22daee288dc73ab76e06ba423c63`）をDB・artifactとも読み取り専用で直接解析した。記事タイトルは「やる夫は流れついたようです 第1話」。`aggregator_article`として119件を抽出し、元レス番号1〜128のうち`5, 11, 48, 56, 57, 58, 64, 115, 121`は欠番のまま保持した。名前`michi`、trip、日時、IDとAAの改行・全角空白を観測し、本文欠落は0件だった。投稿本文の原案に関する説明はあるが原作スレURLはなく、`original_thread_url`はnull。

同作品リンクは別URLで9話記事と1つの「まとめ」記事があり、現在記事の前後ナビゲーションに重複する話記事リンクも候補観測として残す。カテゴリリンクを1件抽出したが、そのリンク先は未取得で目次としての内容・網羅性は未確認。記事公開日時も保存HTMLからは確認できなかった。既存parse ID 1の`unsupported`結果は更新せず、実作品HTML・AA本文・DBはGitに含めない。回帰fixtureは実HTMLのDOM形状を縮約・合成している。

## やる夫たちのいる日常（yaruonichijou.com）I2 adapter

`fc2_yaruonichijou` revision 1は、正確なhost `yaruonichijou.com` の`/blog-entry-<記事番号>.html`だけを記事として認識する。`.ently_outline .ently_text`内の`.aa`を投稿候補領域とし、共通の`番号 名前：... 投稿日：...`headerに加えて、`番号：語り人 ... 日時 ID`形式も投稿headerとして解析する。投稿本文は`.aa`ごとに分け、`br`、全角空白、NBSPを含む字面を保持する。記事外の広告、コメント、`.relate_dl`等は投稿や同記事候補へ含めない。

記事名は`.ently_title`、canonical URLは`link[rel=canonical]`または同じ記事番号を示す`og:url`、公開日時は記事メタデータや日時要素から取得する。目次形式の記事では`.ently_text`内の同host記事リンクを`related_episode_candidate`として残し、投稿headerがないことを診断付きpartialで示す。原作thread候補は記事内リンクが既存したらばidentityとして認識された場合だけ記録し、引用`>>番号`は共通処理で投稿参照として保持する。`/archives.html`等のサイト一覧・カテゴリページは今回の対象外である。別hostのFC2 URLはadapter URLや目次候補として認識しない。

2026-12-14に通常HTTPでread-only smokeを実施した。指定記事`blog-entry-27649.html`はHTTP 200、UTF-8、635,254 bytes。`og:url`をcanonicalとして採用し、公開日時は確認できず、記事本文から投稿headerは0件、同host記事候補は389件、原作thread候補は0件で`listed_post_boundaries_not_found`付きpartialとなった。同サイトの投稿記事`blog-entry-26650.html`は72件（番号1655〜1773）、本文欠落0件、したらばthread候補1件。別形式の`blog-entry-27648.html`は5件（番号4210〜4216の範囲）で、小数秒付き日時と本文を保持した。取得HTMLやDBへの書き込みは行っていない。

## やる夫FOX過去ログ（yarufox.sakura.ne.jp）I2 adapter

`yarufox` adapter revision 1は、確認した`https://yarufox.sakura.ne.jp/FOX/kako/{4桁}/{5桁}/{10桁}.html`形式の過去ログthreadを解析する。2つのディレクトリ値がthread IDの先頭4桁・5桁と一致するURLだけを認識し、identityを`provider=yarufox`、`board_key=FOX`、`thread_key=<10桁ID>`として保存する。query/fragmentはidentityから除き、canonical URLはHTTPSの保存パスとする。

投稿は`dl`直下の`dt`と直後の`dd`から抽出し、共通I2 header parserで元番号、名前、trip、email、日時原表記、uidを保存する。`br`は改行として、全角空白・entity復元後の文字・タブ等は共通text extractorのまま保持する。本文の`>>番号`は投稿参照として保存する。ページ外の広告等は投稿や原作候補に混ぜない。

ページ内ナビゲーションの掲示板トップ`/FOX/`と過去ログ倉庫`/FOX/kako/`を`source_link_candidates`へ保存し、threadページをrepositoryから読み戻す場合も返す。保存ページに作品別旧スレ一覧や次スレへの直接リンクはなく、倉庫URLだけを候補として確認したため、倉庫一覧自体の解析・自動追跡は対応範囲外。投稿内アンカーが確認された別形式、他ホストや別ディレクトリ形式も未対応。

### 保存原本による確認

2026-12-04、既存fetchの保存原本（SHA-256一致、5,116,643 bytes）を一時隔離workspaceへコピーしてI2 parse serviceで解析した。ページタイトルは「やる夫はセカンドライフを送るようです　25スレ目」、identityのthread keyは`1577544220`。投稿2,987件を番号1〜2,987の連番で抽出し、うち1,987件は番号1,000超。日時は2019-12-28 23:43:40〜2022-03-05 03:26:20、本文欠落・空本文はいずれも0件。名前1,041件、trip 1,955件、email 2,977件、日時とuidは各2,987件で抽出した。本文は合計3,156,729文字、改行76,185個、全角空白816,862個を保持し、SQLiteへの隔離保存後の全投稿番号・header・本文も解析結果と一致した。作品DBの読み書きや原本再取得はしていない。

原本のmeta charsetはShift_JIS表記だが、その指定でのstrict decodeに失敗しCP932検出へfallbackするため、標準parse結果は`meta_charset_decode_failed`診断付き`partial`となる。`cp932`指定時もmeta表記との不一致診断`charset_declaration_conflict`付き`partial`だが、いずれも投稿2,987件は読み出せた。文字コード診断を消して`succeeded`扱いにはしない。投稿内の参照33件は`>>番号`引用表記で、リンク形式の参照はなかった。ページ内の次スレ直接リンクはなく、掲示板トップと過去ログ倉庫へのリンクを各2回確認し、候補は各URL1件に重複整理した。実HTML、AA本文、DBはGitに含めず、回帰fixtureは架空データを使用する。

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
