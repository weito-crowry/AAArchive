# I1 原本取得・永続化 詳細設計

状態: DRAFT（I1実装用の設計提案）
前提: I0の品質基盤を利用する。実装開始時に統合済みのmainを基準とする。
上位仕様: [要求仕様](requirements.md)、[基本アーキテクチャ](architecture.md)、[データモデル](data-model.md)、[ロードマップ](roadmap.md)。

## 1. 目的と範囲

作品ワークスペースを作成し、指定URLまたは保存済みHTMLから原本バイトを取得し、出典と取得結果を保持する。取得済み原本から後続の解析を実行できる境界を作る。まとめサイト・したらば固有の解析はI2、原作逆引きはI3とし、I1で先取りしない。

通常の入力は作品名とまとめサイトURL。I1ではURLの取得、リンク候補抽出、一括取得の基本機能までを実現する。リンクの自動選択や原作判定は後続の責務。

## 2. ワークスペース

利用者が指定するディレクトリを1作品のルートとする。root自体はGitリポジトリの外、または.gitignoreで除外済みの場所を推奨する。既存ディレクトリの無関係なファイルを削除しない。

```text
workspace/
  archive.sqlite3
  raw/
    <sha256>.bin
  exports/
  reports/
```

- initは新規DB作成と作品登録。既存の正常なワークスペースは同じ作品なら再利用し、別作品の上書きはしない。
- SQLiteはforeign_keys=ON、適切なbusy_timeoutを設定する。通常は単一書込み主体。接続は処理単位に明示的に閉じる。WALの採否はバックアップとWindows上の実測を考慮し、初期版は不要なら既定journalを利用する。
- DBのschema versionはPRAGMA user_versionを利用し、初期版を1とする。未知の新しいversionを勝手に初期化しない。既存DBへの変更はtransaction内で行う。初期版で汎用migrationフレームワークを作らない。
- DBとrawを一緒に移動すれば再利用できる。DBの識別子・参照にローカル絶対パスを埋め込まない。

## 3. I1物理データ契約

上位論理モデルのうち次の最小集合だけを実装する。日時はUTCのoffset付きISO 8601文字列で保存し、表示時に変換する。

| テーブル | 列（主な制約） |
|---|---|
| projects | id TEXT PK（UUID）、name TEXT NOT NULL、created_at TEXT NOT NULL |
| source_seeds | id INTEGER PK、project_id FK、url TEXT NOT NULL、kind TEXT NOT NULL、created_at TEXT NOT NULL、UNIQUE(project_id,url) |
| raw_artifacts | sha256 TEXT PK、size_bytes INTEGER NOT NULL、relative_path TEXT NOT NULL UNIQUE、created_at TEXT NOT NULL |
| fetch_records | id INTEGER PK、project_id FK、source_kind TEXT NOT NULL、requested_url TEXT、final_url TEXT、import_name TEXT、started_at TEXT NOT NULL、finished_at TEXT NOT NULL、http_status INTEGER、content_type TEXT、charset_hint TEXT、artifact_sha256 FK NULL、status TEXT NOT NULL、error_kind TEXT NULL、error_message TEXT NULL |

- workspaceにつきprojectは1件。DB内部IDと、URL・原本hash・将来のboard/thread/post identityを区別する。
- seed.kindはaggregator_index / aggregator_article / board_index / thread / unknownを候補とする。未確認URLはunknownでよい。
- source_kindはhttp / local_file。ローカル取込は出典URLを任意で指定できる。未指定時に元スレッドURLを捏造しない。import_nameは元ファイル名の記録であり、同一性のキーではない。
- fetch.statusはsucceeded / failed。再利用は新規取得ではなく、既存成功recordを指す操作結果として返す。途中中断で取得記録が未生成なら再実行できる。
- 成功recordはartifact参照必須。失敗recordはartifact参照なしを許容する。HTTP 2xxかつ全体取得を完了したものだけ通常成功とし、部分レスポンス206や上限超過、接続切断、HTTP非成功を成功扱いしない。空本文は診断可能とする。
- headerはcontent-type等の解析に必要な情報のみ保存し、Cookie/認証情報を保存しない。エラー本文・ログも無制限に保存しない。
- 後続のparse recordはfetch_idとartifact hashを参照する。I1でThread/Post/Episodeのテーブルは作らない。

SQLiteのDDL・型名はこの契約に沿って実装し、必要な変更は理由を報告する。

## 4. 原本ストアと取得処理

1. HTTP GETまたはローカルファイルから取得対象のバイト列を読む。
2. 上限を超える場合は失敗とし、途中内容を正常原本として登録しない。
3. SHA-256とbyte数を求める。
4. raw内の一時ファイルから同一ディレクトリの最終名へ安全に確定する。既存hashが一致する原本は共有する。既存原本の不一致・欠落は診断し、別内容で上書きしない。
5. DB transactionでartifactを登録し、成功fetch recordを追加する。原本が保存できない場合は参照先のない成功を作らない。
6. DB登録失敗により孤立ファイルが残っても、次回再利用できる。自動削除しない。

HTTPの原本はHTTP content encodingを展開したレスポンス本文のバイト列と定義する。文字コード復号、改行変換、HTML整形を行う前のデータ。ネットワークの生パケットや圧縮wire表現は保存対象外。

既定の取得は同一requested URLの有効な最新成功recordを再利用する。失敗履歴は残し、成功記録がなければ再試行できる。明示refreshは新しい取得記録を作る。同内容はraw共有、変更内容は別hash。refresh失敗時も既存の成功recordを保持し、今回の失敗と過去の利用可能原本を区別する。ローカル取込は同内容・同出典を再利用し、変化した内容を新しい観測として保存する。

## 5. HTTP取得契約

- Python 3.14対応の同期HTTPクライアントを使用する。httpxを初期候補とし、実機互換性確認後に採用する。依存はuvで固定する。
- http/httpsのみを許可する。redirect後も取得対象URLを記録する。URLのfragment除去以外の正規化を過度に行わず、query・pathの意味を変えない。
- 初期値（設定で変更可能）: timeout 20秒、試行上限3回、同一ホストの取得間隔1秒、本文上限32MiB、1回の一括対象上限200件、redirect上限10。初期は順次取得。
- retryは一時的なネットワーク障害、429、408、5xxを中心に行う。Retry-Afterを尊重するが、過大な待機が必要な場合は中止して再試行可能な失敗として返す。恒常的な404/403を反復しない。間隔制御はretryにも適用する。
- HTTPクライアントの文字列デコード結果を原本にしない。ストリーミングで上限を監視する。成功でもcontent-typeが想定外なら警告を返す。解析可能性はI2の判断とする。
- HTTP処理とsleepを差し替え可能にし、通常テストはfake transportと仮想時計等を使う。実サイトへの負荷試験は行わない。

## 6. リンク抽出

保存済みHTMLを入力とし、a[href]のURL、アンカーテキスト、出現順を抽出する。HTML parserはBeautifulSoup等を候補とし、文字コード判定と解析診断をI2でも再利用できる責務に分離する。復号失敗を黙って文字削除で処理しない。

相対URLは最終取得URLを基準に解決する（有効なHTML base hrefがある場合は考慮）。ローカルHTMLで基準URLが不明な相対リンクは未解決として保持する。fragmentのみ、javascript、mailto等はHTTP取得対象外。

URL/アンカーテキストのinclude/exclude正規表現、同一ホスト限定、上限、重複除去を提供する。正規表現の不正は入力エラー。リンク情報は元の出現を保持し、一括取得対象は解決済みURLで重複除去する。自動巡回・作品範囲の確定はI2/I3で行う。

## 7. CLI契約（初期）

既存のhelp/versionを維持し、以下の操作を追加する。全コマンドは機械可読JSON結果を出力可能とし、診断ログはstderrへ分離する。

| 操作 | 例 |
|---|---|
| workspace作成 | aaarchive project init --workspace PATH --name NAME |
| 状態確認 | aaarchive project status --workspace PATH |
| seed登録 | aaarchive source add --workspace PATH URL --kind unknown |
| 取得 | aaarchive acquire --workspace PATH URL [--refresh] |
| ローカル取込 | aaarchive acquire --workspace PATH --file FILE [--source-url URL] |
| リンク抽出 | aaarchive links --workspace PATH --fetch-id ID [フィルタ] |
| 一括取得 | aaarchive acquire --workspace PATH --links-from ID [フィルタ] |

URL・file・links-fromは排他的。具体的な引数名はCLIテストで固定する。project init以外は既存workspaceを要求する。acquireの結果にはfetch_id、status、reused、requested/final URL、hash、size、失敗理由を含める。複数対象は成功/再利用/失敗を分け、失敗対象の後も継続する。終了コード0は対象処理成功（再利用含む）、1は処理失敗または部分失敗、2はCLI入力不正を基本とする。未取得を成功として返さない。全原本本文を標準出力へ流さない。

## 8. 実装・テストの順序

- I1-A: workspace、SQLite v1、RawStore、local import。初期化・再利用、hash、再取得差異、欠落/破損、Unicodeパス、移動、DB登録失敗。
- I1-B: HTTP取得、記録、cache、refresh、retry、間隔、上限、非成功/部分応答、redirect。fake transportを中心に確認。
- I1-C: HTMLリンク抽出、フィルタ、一括取得、CLI、品質報告、README更新。I2用の原本参照境界を提供する。

I1は同一作業branchで実施し、必要以上にPRや承認工程を細分化しない。品質検査はI0の入口を使用する。SQLite接続を閉じ、.gitignoreが実際のworkspace/raw/export/reportとSQLite sidecarを除外するか代表パスで確認する。実サイトsmokeは利用可能な公開ページを少数取得し、失敗を含む結果を記録する。実作品本文はGitに含めない。

## 9. 受入と未確定事項

- 原本バイト・hash・DB参照の一致、URLと内容の追跡、正常cache利用、refresh差異、失敗後の再開、リンク抽出・一括取得の成功/部分失敗を検証する。
- 通常回帰をpytest-xdistで実行し、Ruff、mypy、stage-0/worktreeサイズ検査、diff-checkを確認する。
- 実証は取得経路に限定し、原作スレッド特定・AA解析の成功とはみなさない。
- 上記の技術候補と取得上限は設計上の初期値。サイト個別のHTML規則、照合規則、作者判定、LLM、I2以降のDDLは未確定。I1の実装・実測で必要な小変更を許容し、設計逸脱と理由を報告する。
