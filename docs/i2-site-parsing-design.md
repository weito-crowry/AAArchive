# I2 サイト解析・共通投稿モデル 詳細設計

状態: DRAFT（I2実装用の設計提案）
前提: I1の取得・原本ストア・workspaceを使用する。
上位仕様: [要求仕様](requirements.md)、[基本アーキテクチャ](architecture.md)、[データモデル](data-model.md)、[探索・照合・作品整理](discovery-curation.md)、[ロードマップ](roadmap.md)。

## 1. 目的・範囲

取得済みの掲示板ログ、まとめ目次、まとめ記事を共通モデルへ変換して保存し、I3がHTML固有の構造を意識せずに原作候補探索・投稿照合を行えるようにする。

I2はURLの認識、保存HTMLの解析、解析結果の永続化と取得までを対象とする。自動巡回、探索予算の管理、原作レス対応の確定、作者同一性・作品所属、エピソード確定、LLM呼出しは行わない。サイト解析器自身は外部通信を行わない。

初期対象:
- したらばの過去ログ・通常閲覧HTML、取得可能な掲示板スレッド一覧/過去ログ一覧。
- まとめ目次/記事の実ページ1系統以上。実証対象「文化汚染（サブカル）なのは」の利用者指定seedは https://rss.r401.net/yaruo/categories/15204 。RSS型インデックスと記事本文を掲載するサイトを異なる役割として扱う。
- 実証対象のまとめ記事候補は https://yarucha.blog.fc2.com/blog-entry-1012.html 等を起点とし、作品対応・HTML構造・取得可能性を実物で確認する。これらのURLの現時点の到達性や対応関係は設計で保証しない。
- 実原本が取得不能なら既存の保存済みHTMLを参考にする。架空fixtureによる成功と実ページの成功を区別し、未確認のサイトを対応済みとしない。

## 2. モジュールと責務

共通decode、共通投稿モデル、URL identity、アダプター登録・選択、解析サービス、解析repositoryを分離する。I1のHTTP取得・SHA-256・FetchRecord・リンク抽出を再利用し、別の収集基盤を作らない。

- BoardAdapter: recognize(URL/HTML hints)、canonical thread identity、board indexの候補抽出、thread HTMLの投稿抽出。
- AggregatorAdapter: recognize、index entries、article metadata、掲載レス抽出。
- 解析器は原本バイトまたは共通decoderによる文字列、fetch情報、明示指定されたページ種別を受け、型付きの解析結果を返す。DB・HTTP・LLMに依存しない。
- レジストリは既知adapterのid、revision、対応ページ種別と検出条件を保持する。自動判定できない場合は明示指定を許容する。ただし明示指定は解析成功を保証しない。複数の有力adapterや未対応形式は診断として返す。
- 共通a[href]抽出は候補発見に利用できるが、汎用リンク列をそのまま確定した作品目次・掲示板一覧とみなさない。
- 固有のselector、投稿ヘッダ規則、本文の境界検出は各adapterに置く。共通化は2系統目で実際に共通する処理を確認してから行う。

想定ページ種別: board_index / thread / aggregator_index / aggregator_article。未対応は明示的に区別する。RSSインデックスと記事ホストが異なっても共通モデルで接続できる構造とする。

## 3. 入力・解析結果の共通契約

ParseInput: fetch_id、artifact_sha256、requested_url、final_url、content_type、charset_hint、原本bytes、任意のadapter/page_kind指定。

ParseOutcome: adapter_id、adapter_revision、page_kind、encoding、encodingの選択根拠、状態、診断、ページmetadata、抽出レコード集合。状態は succeeded / partial / failed / unsupported とする。未取得・失敗FetchRecordは解析成功にしない。

診断にはcode、severity、対象の位置/参照、短いmessageを含める。投稿本文全体は診断へ複製しない。抽出に失敗した位置を追跡できる。対応HTMLに見えるが投稿境界を認識できない場合、空の正常結果を返さない。実際の空一覧を確認できる場合は空結果の理由を記録する。

原本参照はfetch_id、artifact_sha256、解析内ordinal・必要に応じてDOM locatorを組み合わせる。HTML parserから正確なbyte offsetを取得できない場合は推測しない。再解析による位置変化はparse_idで区別する。

## 4. 文字コードとAA本文

I1 decoderを共有する。BOM、HTTP charset、meta charset、UTF-8、検出charsetを基礎とし、したらば実データでEUC-JP・CP932等の必要性を評価する。日本語サイトの宣言と実encodingが異なる場合は警告、明示encoding指定等の実用的な修正手段を提供する。strict decodeが通ることだけで正しい文字コードと断定しない。原本は変更しない。

本文抽出規則:
- 投稿headerとbodyを分離し、HTML entityをテキストとして復元する。
- brを改行へ変換する。pre、本文コンテナのテキスト、改行、連続空白、全角空白、NBSP、タブを意味なく圧縮しない。get_text(strip=True)、一般的なwhitespace collapse、全行stripをAA本文に適用しない。
- HTMLソースのインデントやレイアウト用タグによって架空の改行・空白を挿入しない。サイトごとの本文抽出規則をfixtureで明示する。
- AAの表示用整形、照合用正規化は別工程。本文は抽出器の観測結果として保存する。原本HTMLとの逐語/視覚的な一致は実fixtureで確認する。
- 引用アンカー、外部リンクは本文の文字表現を保持しつつ、必要な参照を別レコードで抽出する。解決不能な参照を架空の投稿に結び付けない。
- script/style等を正文として混入させない。HTMLや投稿本文を実行指示として扱わない。

## 5. したらばアダプター

identity: provider=shitaraba、board_key=カテゴリ/掲示板番号、thread_key=元スレッドkey。取得済みURLのread.cgi・read_archive.cgi等の形式を認識し、末尾のレス範囲指定・query・fragmentはthread identityから分離する。URL正規化は同一性のためであり、取得URLを消去しない。rawmode等の対応を実HTML未確認で宣言しない。thread keyの時刻解釈はI3で利用する候補情報に留める。

board indexはタイトル、元リンク、canonical thread候補、掲載順、取得可能ならスレッドkey・投稿件数等を抽出する。ページングや次一覧リンクを候補として保持するがI2では自動追跡しない。原作リンクと一覧の誘導リンクを区別する。

thread HTMLでは実際のdt/dd・アンカー形式を観測し、番号、名前、trip、email、日時原表記、uid、bodyを抽出する。旧aa-matome-toolsのアンカー主導解析とフォールバックを参考にできるが、番号再採番とlossy decodeを継承しない。名前欄は元表記を保存し、抽出可能なトリップ・メール情報を別属性にする。日時はサイトの時刻仕様が確認できる場合のみtimezone付きの解析値を作る。欠けている値はnull。

欠番は埋めない。削除レスは観測可能な表示を保持する。番号不明は観測のみ保存し、stable Postを生成しない。同じ番号の重複は全観測を残し、矛盾診断を付ける。threadの明確な同一性が得られないローカルHTMLは未解決のthread観測とし、ファイル名を恒久thread keyにしない。I3で候補として参照できる。

## 6. まとめサイトアダプター

index entry: 掲載ordinal、リンク先URL、記事タイトル/表示名、話数・掲載日等の抽出可能な情報、元の表示文字列。記事の公開日と原作投稿日を区別する。同じURLの複数掲載を観測として保持し、候補取得側で重複除去できるようにする。話順は候補値として扱い、確定エピソード順にしない。

article: canonical article URL/key、title、サイト掲載日時、元スレッドリンク候補、掲載レス集合と診断。原作リンクは記事全体と個々の掲載レスのどちらに属するかを保持する。

listed post: 掲載ordinal、原レス番号（nullable）、投稿者元表記、名前、trip、email、日時原表記/解析値、uid、本文、元リンク候補。投稿情報を欠く掲載本文も境界が確実なら観測として保持する。レスの欠落・重複・連結・分割を勝手に補正しない。ヘッダの改変、読者反応、記事前後の管理人コメントは確定作者投稿にしない。

対象記事のHTMLを実際に取得してselector/境界を決定する。最初の実サイトアダプターは目次と掲載レスを実用的に抽出できるものを優先する。利用者指定RSSインデックスが到達不能でも、取得できる代替目次を選び、理由と未実施範囲を記録する。2サイト目以降の万能化は要求しない。

## 7. 永続化・schema v2

I1のprojects、source_seeds、raw_artifacts、fetch_recordsを保持したまま解析用テーブルを追加する。新規workspaceはv2。既存v1は明示的なproject migrate操作でv2へ更新する。移行は単一transactionで行い、失敗時rollback。原本ファイルと既存FetchRecordを変更しない。既知v1→v2以外の未知schemaを自動初期化しない。移行前のDBバックアップと移行後の参照確認を文書化する。複雑なmigration基盤は作らない。

以下の論理対応を実装する。具体的な列名・DDLは設計に沿って確定し、公開する読み取りmodelをテストで固定する。

| 論理テーブル | 主な契約 |
|---|---|
| parse_records | fetch_id、artifact hash、adapter id/revision、page_kind、encoding、入力指紋、状態、時刻 |
| parse_diagnostics | parse_id、code、severity、ordinal/位置、message |
| boards | provider + board_keyのunique identity、canonical URL |
| threads | board_id + thread_keyのunique identity、canonical URL |
| thread_observations | parse_id、thread_id nullable、title、元URL等 |
| board_index_entries | parse_id、ordinal、候補thread identity/URL、title、補助metadata |
| posts | thread_id + original_numberのunique identity |
| post_observations | parse_id、ordinal、post_id nullable、番号原表記/値、投稿メタ・本文・警告 |
| post_references | post_observation_id、引用表記、元リンク、参照番号等の候補 |
| aggregate_articles | adapter/site identity + article keyのunique identity |
| article_observations | parse_id、article_id nullable、title、掲載日時、元スレッド候補 |
| aggregate_index_entries | parse_id、ordinal、記事候補URL、title、話数候補等 |
| listed_posts | parse_id、article_id nullable、ordinal、原投稿メタ、本文 |
| source_link_candidates | 所属するparse/article/post等の参照、URL、用途、元表記 |

単純な属性集合は型付きJSON列等にまとめてもよい。重要なのはidentityと観測の区別、元資料への参照、順序、欠落・診断の保持。I3のMatchCandidate、I4以降のauthor/decision/episode用テーブルは作らない。すべての候補に解決済み外部IDを要求しない。

入力指紋はfetch_id、hash、最終URL、adapter id/revision、page_kind、encoding指定等の実際に解析へ影響する入力から決める。原本hashだけで別URLのHTMLを同一解析にしない。同条件の既存成功結果は再利用できる。明示再解析、異なるadapter revision、入力変更では新しいparse recordを作り、旧観測を残す。partial/failedは明示再実行可能とする。解析結果と診断はtransactionで保存し、失敗で半端な成功観測を残さない。

## 8. CLI・外部利用

I1のJSON・終了コードの方針を継承する。提案する最小コマンド:

| 操作 | CLI例 |
|---|---|
| schema更新 | aaarchive project migrate --workspace PATH |
| adapter一覧 | aaarchive adapters list |
| 保存原本解析 | aaarchive parse --workspace PATH --fetch-id ID [--kind KIND] [--adapter ID] [--encoding NAME] [--refresh] |
| 解析一覧 | aaarchive parsed list --workspace PATH [--fetch-id ID] |
| 解析内容 | aaarchive parsed show --workspace PATH --parse-id ID [--limit N] [--offset N] [--include-body] |

既定の解析応答はparse_id、種別、adapter/revision、encoding、件数、診断概要と再利用状態。全文は要求時のみページ分割して返す。保存された共通modelをI3から直接読み取るrepository APIを提供する。CLI stdoutを再解析することを中核サービスの依存条件にしない。部分解析・未対応・失敗は区別し、終了コード1、入力不正は2を基本とする。

## 9. 実装順序・受入

I2-A 共通model/adapter registry/解析repository/schema v2/CLI基盤。v1 migration、既存原本・取得履歴の保持、解析結果の再利用・旧revision保持を確認。
I2-B したらばURL identity、board index、thread parser、本文とheader・引用の抽出。旧保存HTMLまたは取得可能な実ログで確認。
I2-C まとめインデックスと記事アダプター。実証対象の利用可能な目次1件・記事1件程度を優先し、必要なRSSインデックス→別ホスト記事の候補出力を実装する。全作品取得は行わない。
I2-D 共通経路の統合確認、JSON/ページング、README/受入記録。I3の候補探索・照合に必要な投稿メタが取得できるかを明示する。

受入:
- 架空fixtureで、記事・スレッド・投稿件数、番号、名前/trip、日時/uid、本文の改行・空白・entityを期待値と比較する。Shift-JIS/CP932/EUC-JP等は実際の対応対象に合わせる。
- 目次の掲載順、複数ホスト・重複リンク、元リンク候補、非連続レス、欠落項目、削除・重複・未認識HTML、途中失敗の診断を確認する。
- thread identityをURL variantで共有し、別board/threadを混同しない。番号不明の投稿を再採番しない。
- v1→v2でI1の取得レコード、原本バイト/hash、workspace移動、既存CLIを維持する。解析の再実行は原本を再取得しない。
- 実サイトsmokeは取得上限を守り、対象URL、fetch/parse ID、encoding、抽出件数、選択した原文との照合、未確認事項をローカル証跡に残す。過去ログ保存ファイルでも実形式の検証は可能だが、ライブ取得成功とは区別する。実作品HTML・本文・DBをGitへ入れない。
- I0品質規約を適用。pytest-xdistで全通常テスト、Ruff、mypy strict、サイズ検査、diff-checkを確認。
- 実ページが取得不能なら、fixture・既存保存HTMLで実装可能な範囲を完了し、外部依存の残件だけ明示する。未確認の実サイト解析・原作特定を成功としない。

## 10. 未確定事項

実ページごとのselector・header形式、対応可能な取得URL variant、文字コード例外、実証サイトの到達性、詳細DDL・型名、CLI引数の小調整。I2の実装・観測で確定する。原作探索の候補生成・評価閾値、作品所属、LLM、エピソード整理はI3以降で決定する。
